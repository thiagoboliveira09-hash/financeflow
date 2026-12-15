# FinanceFlow Backup Engine

Cópia independente dos dados do FinanceFlow (Base44), feita fora do Base44, todo dia às 03h17 (Brasília), pelo GitHub Actions. Funciona com o computador desligado e sem conversa aberta com o Claude.

**Este repositório guarda só o código do motor. Nunca grave aqui dados da empresa, backups, tokens ou senhas.**

## O que cada execução gera

- `entities/<Entidade>.jsonl` — os registros originais, um por linha.
- `database.sqlite` — cópia para consulta (tabela `registros` + uma visão `v_<Entidade>` por entidade), conferida com `PRAGMA integrity_check`.
- `manifest.json` — id, datas, contagem por entidade, falhas, versão do motor.
- `checksums.sha256` — hash de cada arquivo.

Tudo vai num pacote `financeflow-backup-<id>.tar.gz`, **cifrado com age** (chave pública) e enviado ao armazenamento externo (Backblaze B2, S3-compatível) em `financeflow-backups/<tipo>/AAAA/MM/DD/<id>/`.
Ficam fora (guardam segredos): `ApiCredential`, `BtgConnection`. Entidade nova no app → incluir em `engine/entidades.json`.

## Segredos do repositório (Settings → Secrets and variables → Actions)

| Nome | O que é | Quem cria |
|---|---|---|
| `BASE44_API_KEY` | chave de API do Base44, **só de leitura** | Thiago |
| `AGE_RECIPIENT` | chave pública age (`age1…`) | Thiago (comando abaixo) |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_KEY_ID`, `S3_APP_KEY` | bucket do Backblaze B2 com Object Lock e chave só de gravação | Thiago |

Sem `S3_BUCKET` o motor roda em **modo validação**: copia, confere e descarta (nada fica guardado). Com `S3_BUCKET` e sem `AGE_RECIPIENT`, ele se recusa a enviar.

## Chave de criptografia

No seu computador: `age-keygen -o financeflow-backup.key`. A linha `public key: age1…` vai no segredo `AGE_RECIPIENT`. O arquivo `financeflow-backup.key` (chave **privada**) fica só com você, em dois lugares seguros (gerenciador de senhas + cópia offline). Sem ela não dá para abrir os backups.

## Restaurar / consultar

```
age -d -i financeflow-backup.key -o backup.tar.gz financeflow-backup-<id>.tar.gz.age
tar xzf backup.tar.gz
sqlite3 <id>/database.sqlite "select dados from v_Client limit 5"
```

## Rodar à mão

Actions → Backup FinanceFlow → Run workflow (tipo `full`, `preventive` ou `monthly`; entidades opcionais para backup seletivo).
