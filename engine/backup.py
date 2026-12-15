#!/usr/bin/env python3
"""FinanceFlow Backup Engine — cópia independente dos dados do FinanceFlow (Base44).

Gera, numa pasta de trabalho:
  entities/<Entidade>.jsonl   registros originais, um por linha (JSON fiel, sem conversão)
  database.sqlite             cópia portátil para consulta (tabela `registros` + visão por entidade)
  manifest.json               id, datas, contagens, tamanhos, hashes, falhas, versão
  checksums.sha256            hash de cada arquivo
e empacota tudo em financeflow-backup-<id>.tar.gz, cifrado com age (chave PÚBLICA) quando
AGE_RECIPIENT está definido, e envia ao armazenamento S3-compatível (Backblaze B2) quando
as variáveis S3_* existem. Sem destino configurado, roda em modo validação (nada é guardado).

Variáveis de ambiente:
  BASE44_API_KEY   (obrigatória) chave de API do Base44 — preferir uma chave SÓ DE LEITURA
  BASE44_APP_URL   padrão https://finance-flow-00f0226d.base44.app
  AGE_RECIPIENT    chave pública age (age1...) — a privada fica só com o Thiago
  S3_ENDPOINT, S3_BUCKET, S3_KEY_ID, S3_APP_KEY, S3_PREFIX (padrão financeflow-backups)
  BACKUP_TIPO      full | preventive | monthly (padrão full)
  ENTIDADES        lista separada por vírgula para backup seletivo (padrão: todas do inventário)
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
import uuid
from pathlib import Path

import requests

VERSAO_MOTOR = "1.0.0"
AQUI = Path(__file__).resolve().parent
INVENTARIO = AQUI / "entidades.json"
PAGINA = 500
TZ_SP = dt.timezone(dt.timedelta(hours=-3))


def log(msg: str, **extra) -> None:
    print(json.dumps({"t": dt.datetime.now(dt.timezone.utc).isoformat(), "msg": msg, **extra}, ensure_ascii=False), flush=True)


def sha256_arquivo(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


class Base44:
    def __init__(self, url: str, chave: str):
        self.url = url.rstrip("/") + "/api/entities"
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {chave}", "Accept": "application/json"})

    def _get(self, caminho: str, params: dict) -> list:
        for tentativa in range(6):
            try:
                r = self.s.get(f"{self.url}/{caminho}", params=params, timeout=120)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(f"HTTP {r.status_code}")
                r.raise_for_status()
                dados = r.json()
                if isinstance(dados, dict):  # formatos defensivos
                    dados = dados.get("items") or dados.get("records") or dados.get("data") or []
                return dados
            except (requests.RequestException, ValueError) as e:
                espera = min(60, 2 ** tentativa)
                log("falha de leitura, tentando de novo", entidade=caminho, tentativa=tentativa + 1, erro=str(e), espera_s=espera)
                time.sleep(espera)
        raise RuntimeError(f"não consegui ler {caminho} depois de 6 tentativas")

    def todos(self, entidade: str):
        """Lê todos os registros, paginando por created_date (ordem estável)."""
        skip = 0
        while True:
            pag = self._get(entidade, {"limit": PAGINA, "skip": skip, "sort_by": "created_date"})
            yield from pag
            if len(pag) < PAGINA:
                return
            skip += PAGINA


def criar_sqlite(caminho: Path) -> sqlite3.Connection:
    con = sqlite3.connect(caminho)
    con.executescript(
        """
        CREATE TABLE backup_info (chave TEXT PRIMARY KEY, valor TEXT);
        CREATE TABLE registros (
            entidade      TEXT NOT NULL,
            id            TEXT NOT NULL,
            company_id    TEXT,
            created_date  TEXT,
            updated_date  TEXT,
            dados         TEXT NOT NULL,   -- registro original em JSON (fonte fiel)
            PRIMARY KEY (entidade, id)
        );
        CREATE INDEX ix_reg_empresa ON registros(entidade, company_id);
        CREATE INDEX ix_reg_atualizado ON registros(entidade, updated_date);
        """
    )
    return con


def main() -> int:
    chave = os.environ.get("BASE44_API_KEY", "").strip()
    if not chave:
        log("BASE44_API_KEY não definida")
        return 2
    app_url = os.environ.get("BASE44_APP_URL", "https://finance-flow-00f0226d.base44.app")
    tipo = os.environ.get("BACKUP_TIPO", "full")
    inv = json.loads(INVENTARIO.read_text(encoding="utf-8"))
    fora = set(inv["fora_do_backup"])
    pedidas = [e.strip() for e in os.environ.get("ENTIDADES", "").split(",") if e.strip()]
    entidades = [e for e in (pedidas or inv["entidades"]) if e not in fora]

    inicio = dt.datetime.now(dt.timezone.utc)
    bid = inicio.astimezone(TZ_SP).strftime("%Y-%m-%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    trab = Path(os.environ.get("BACKUP_DIR", "/tmp/ffbackup")) / bid
    (trab / "entities").mkdir(parents=True, exist_ok=True)
    api = Base44(app_url, chave)
    con = criar_sqlite(trab / "database.sqlite")

    resumo, falhas = [], []
    for nome in entidades:
        t0 = time.time()
        arq = trab / "entities" / f"{nome}.jsonl"
        n = 0
        ids = set()
        dup = 0
        try:
            with arq.open("w", encoding="utf-8") as f:
                for reg in api.todos(nome):
                    linha = json.dumps(reg, ensure_ascii=False, separators=(",", ":"))
                    f.write(linha + "\n")
                    rid = str(reg.get("id", ""))
                    if not rid:
                        falhas.append({"entidade": nome, "erro": "registro sem id"})
                    if rid in ids:
                        dup += 1
                        continue
                    ids.add(rid)
                    con.execute(
                        "INSERT INTO registros VALUES (?,?,?,?,?,?)",
                        (nome, rid, reg.get("company_id"), reg.get("created_date"), reg.get("updated_date"), linha),
                    )
                    n += 1
            con.commit()
            con.execute(f'CREATE VIEW IF NOT EXISTS "v_{nome}" AS SELECT id, company_id, created_date, updated_date, dados FROM registros WHERE entidade = \'{nome}\'')
            item = {"entidade": nome, "registros": n, "bytes": arq.stat().st_size, "segundos": round(time.time() - t0, 1)}
            if dup:
                item["repetidos_na_paginacao"] = dup  # registro mudou de posição durante a leitura
            resumo.append(item)
            log("entidade copiada", **item)
        except Exception as e:  # noqa: BLE001
            falhas.append({"entidade": nome, "erro": str(e)})
            log("falha na entidade", entidade=nome, erro=str(e))

    fim_coleta = dt.datetime.now(dt.timezone.utc)
    for k, v in {"backup_id": bid, "tipo": tipo, "inicio": inicio.isoformat(), "fim_coleta": fim_coleta.isoformat(), "versao_motor": VERSAO_MOTOR}.items():
        con.execute("INSERT INTO backup_info VALUES (?,?)", (k, v))
    con.commit()
    integridade = con.execute("PRAGMA integrity_check").fetchone()[0]
    total_sqlite = con.execute("SELECT COUNT(*) FROM registros").fetchone()[0]
    con.close()
    total = sum(r["registros"] for r in resumo)
    if integridade != "ok":
        falhas.append({"validacao": "sqlite", "erro": integridade})
    if total_sqlite != total:
        falhas.append({"validacao": "contagem", "erro": f"sqlite {total_sqlite} x jsonl {total}"})

    checks = {str(p.relative_to(trab)): sha256_arquivo(p) for p in sorted(trab.rglob("*")) if p.is_file()}
    (trab / "checksums.sha256").write_text("".join(f"{h}  {c}\n" for c, h in checks.items()), encoding="utf-8")
    manifesto = {
        "backup_id": bid, "tipo": tipo, "app": "FinanceFlow", "app_url": app_url,
        "inicio": inicio.isoformat(), "fim_coleta": fim_coleta.isoformat(),
        "consistencia": "sem snapshot transacional: entidades lidas em sequência dentro do intervalo inicio–fim_coleta",
        "versao_motor": VERSAO_MOTOR, "entidades_incluidas": len(resumo), "registros": total,
        "fora_do_backup": sorted(fora), "entidades": resumo, "falhas": falhas,
        "sqlite_integrity_check": integridade, "status": "ok" if not falhas else "com_falhas",
    }
    (trab / "manifest.json").write_text(json.dumps(manifesto, ensure_ascii=False, indent=2), encoding="utf-8")

    pacote = trab.parent / f"financeflow-backup-{bid}.tar.gz"
    with tarfile.open(pacote, "w:gz") as tar:
        tar.add(trab, arcname=bid)
    final = pacote
    destinatario = os.environ.get("AGE_RECIPIENT", "").strip()
    if destinatario:
        final = pacote.with_suffix(pacote.suffix + ".age")
        subprocess.run(["age", "-r", destinatario, "-o", str(final), str(pacote)], check=True)
        pacote.unlink()
    log("pacote pronto", arquivo=final.name, bytes=final.stat().st_size, cifrado=bool(destinatario))

    if os.environ.get("S3_BUCKET"):
        if not destinatario:
            log("recusado: não envio pacote sem criptografia para o armazenamento externo")
            return 3
        import boto3  # só quando há destino

        s3 = boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT"], aws_access_key_id=os.environ["S3_KEY_ID"], aws_secret_access_key=os.environ["S3_APP_KEY"])
        d = inicio.astimezone(TZ_SP)
        prefixo = f"{os.environ.get('S3_PREFIX', 'financeflow-backups')}/{tipo}/{d:%Y/%m/%d}/{bid}"
        s3.upload_file(str(final), os.environ["S3_BUCKET"], f"{prefixo}/{final.name}")
        s3.put_object(Bucket=os.environ["S3_BUCKET"], Key=f"{prefixo}/manifest.json", Body=json.dumps(manifesto, ensure_ascii=False, indent=2).encode())
        # leitura de volta: confere tamanho do que ficou guardado
        cab = s3.head_object(Bucket=os.environ["S3_BUCKET"], Key=f"{prefixo}/{final.name}")
        if cab["ContentLength"] != final.stat().st_size:
            log("tamanho no armazenamento diferente do local", local=final.stat().st_size, remoto=cab["ContentLength"])
            return 4
        log("enviado e conferido", destino=f"s3://{os.environ['S3_BUCKET']}/{prefixo}/")
    else:
        log("modo validação: nenhum destino configurado, nada foi guardado fora")

    shutil.rmtree(trab, ignore_errors=True)
    log("fim", status=manifesto["status"], entidades=len(resumo), registros=total, falhas=len(falhas))
    return 0 if not falhas else 1


if __name__ == "__main__":
    sys.exit(main())
