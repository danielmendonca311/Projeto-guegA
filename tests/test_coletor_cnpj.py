import os, sqlite3, sys, tempfile, unittest
from datetime import date
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import coletor_cnpj as c

CNPJ = "35467604000127"

class T(unittest.TestCase):
    def test_validacao(self):
        self.assertTrue(c.cnpj_valido("35.467.604/0001-27"))
        self.assertTrue(c.cnpj_valido("35467604000984"))
        self.assertFalse(c.cnpj_valido("35467604000128"))
        self.assertFalse(c.cnpj_valido("11111111111111"))

    def test_janelas(self):
        j = list(c.janelas_mensais(date(2026, 1, 15), date(2026, 3, 10)))
        self.assertEqual(j, [(date(2026,1,15), date(2026,1,31)), (date(2026,2,1), date(2026,2,28)), (date(2026,3,1), date(2026,3,10))])

    def test_fluxo_completo_com_mock(self):
        def fake(url, **kw):
            if "brasilapi" in url:
                return {"razao_social": "ESTRATEGICA ENGENHARIA LTDA", "uf": "SP",
                        "descricao_situacao_cadastral": "ATIVA", "data_inicio_atividade": "1991-03-05",
                        "qsa": [{"nome_socio": "FULANO", "qualificacao_socio": "Sócio-Administrador"}],
                        "cnaes_secundarios": [{"codigo": 7112000, "descricao": "Engenharia"}]}
            if "pagina=1" in url:
                return {"totalPaginas": 2, "data": [
                    {"numeroControlePNCP": "A-1", "niFornecedor": "35467604000984", "valorGlobal": 100.0,
                     "orgaoEntidade": {"cnpj": "1", "razaoSocial": "DER X"}, "unidadeOrgao": {"ufSigla": "SE"}},
                    {"numeroControlePNCP": "B-1", "niFornecedor": "99999999000199", "valorGlobal": 5}]}
            return {"totalPaginas": 2, "data": [
                {"numeroControlePNCP": "A-2", "niFornecedor": CNPJ, "valorGlobal": 50.0,
                 "orgaoEntidade": {"cnpj": "1", "razaoSocial": "DER X"}, "unidadeOrgao": {"ufSigla": "SE"}}]}
        c.http_get_json = fake
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "t.db")
            os.chdir(d)
            c.main([CNPJ, "--db", db, "--desde", "2026-01-01", "--ate", "2026-01-31", "--pausa", "0", "--csv"])
            con = sqlite3.connect(db)
            self.assertEqual(con.execute("select count(*) from contratos").fetchone()[0], 2)
            self.assertEqual(con.execute("select count(*) from socios").fetchone()[0], 1)
            self.assertTrue(os.path.exists(os.path.join(d, "contratos.csv")))
            c.main([CNPJ, "--db", db, "--desde", "2026-01-01", "--ate", "2026-01-31", "--pausa", "0", "--so-matriz", "--sem-cadastro"])
            self.assertEqual(con.execute("select count(*) from contratos").fetchone()[0], 2)

if __name__ == "__main__":
    unittest.main()
