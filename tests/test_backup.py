"""Testes do motor sem rede: a API do Base44 é simulada."""
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import backup  # noqa: E402


def falso(registros_por_entidade):
    def todos(self, entidade):
        yield from registros_por_entidade.get(entidade, [])
    return todos


class TestMotor(unittest.TestCase):
    def rodar(self, dados, entidades="Client,AccountPayable"):
        tmp = tempfile.mkdtemp()
        env = {"BASE44_API_KEY": "x", "ENTIDADES": entidades, "BACKUP_DIR": tmp}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(backup.Base44, "todos", falso(dados)):
            for k in ("AGE_RECIPIENT", "S3_BUCKET"):
                os.environ.pop(k, None)
            code = backup.main()
        pacote = next(Path(tmp).glob("financeflow-backup-*.tar.gz"))
        with tarfile.open(pacote) as t:
            t.extractall(tmp, filter="data")
        pasta = next(p for p in Path(tmp).iterdir() if p.is_dir())
        return code, pasta

    def test_preserva_valores_e_tipos(self):
        reg = {"id": "a1", "company_id": "c", "amount": 1234.56, "zero": 0, "falso": False, "vazio": "", "nulo": None,
               "cnpj": "00948562000174", "created_date": "2026-12-01T10:00:00", "updated_date": "2026-12-02T10:00:00"}
        code, pasta = self.rodar({"AccountPayable": [reg], "Client": []})
        self.assertEqual(code, 0)
        linha = (pasta / "entities" / "AccountPayable.jsonl").read_text(encoding="utf-8").strip()
        self.assertEqual(json.loads(linha), reg)  # nulo, zero, falso, vazio e zeros à esquerda preservados
        con = sqlite3.connect(pasta / "database.sqlite")
        self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        dados = json.loads(con.execute("SELECT dados FROM registros WHERE id='a1'").fetchone()[0])
        self.assertEqual(dados["amount"], 1234.56)
        self.assertEqual(con.execute('SELECT COUNT(*) FROM "v_AccountPayable"').fetchone()[0], 1)

    def test_manifesto_e_hashes(self):
        code, pasta = self.rodar({"Client": [{"id": "1"}, {"id": "2"}], "AccountPayable": []})
        m = json.loads((pasta / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["registros"], 2)
        self.assertEqual(m["status"], "ok")
        self.assertIn("ApiCredential", m["fora_do_backup"])
        self.assertIn("entities/Client.jsonl", (pasta / "checksums.sha256").read_text())

    def test_segredos_nunca_entram(self):
        code, pasta = self.rodar({"ApiCredential": [{"id": "s", "api_key": "segredo"}]}, entidades="ApiCredential")
        self.assertFalse((pasta / "entities" / "ApiCredential.jsonl").exists())

    def test_repetido_na_paginacao_conta_uma_vez(self):
        code, pasta = self.rodar({"Client": [{"id": "1"}, {"id": "1"}], "AccountPayable": []})
        m = json.loads((pasta / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["registros"], 1)


if __name__ == "__main__":
    unittest.main()
