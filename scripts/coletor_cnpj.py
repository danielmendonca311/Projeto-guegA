#!/usr/bin/env python3
"""Coleta dados públicos de uma empresa pelo CNPJ e grava em SQLite.

Fontes:
  - Cadastro: BrasilAPI  (GET /api/cnpj/v1/{cnpj})
  - Contratos: PNCP      (GET /api/consulta/v1/contratos)

Só usa a biblioteca padrão do Python 3.8+.

Exemplos:
  python scripts/coletor_cnpj.py 35.467.604/0001-27
  python scripts/coletor_cnpj.py 35467604000127 --desde 2024-01-01 --db dados.db --csv
  python scripts/coletor_cnpj.py 35467604000127 --orgao <CNPJ_DO_ORGAO> --orgao <OUTRO>

Atenção:
  - O PNCP filtra contratos por órgão e por data, não por fornecedor. O filtro por
    fornecedor é feito aqui, comparando o campo niFornecedor. Sem --orgao o script varre
    todos os contratos do período (lento). Informe os órgãos para acelerar.
  - Por padrão casa pela raiz do CNPJ (8 primeiros dígitos), o que inclui as filiais.
    Use --so-matriz para casar o CNPJ exato.
  - Nomes de campos das APIs devem ser conferidos na documentação oficial: as APIs mudam.
"""
import argparse
import csv
import json
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

BRASILAPI = "https://brasilapi.com.br/api/cnpj/v1/{cnpj}"
PNCP_CONTRATOS = "https://pncp.gov.br/api/consulta/v1/contratos"
USER_AGENT = "coletor-cnpj/1.0"

SCHEMA = """
CREATE TABLE IF NOT EXISTS empresa (
  cnpj TEXT PRIMARY KEY, razao_social TEXT, nome_fantasia TEXT, situacao TEXT,
  data_abertura TEXT, capital_social REAL, porte TEXT, natureza_juridica TEXT,
  cnae_principal TEXT, cnae_principal_desc TEXT, municipio TEXT, uf TEXT,
  logradouro TEXT, email TEXT, telefone TEXT, coletado_em TEXT, bruto_json TEXT
);
CREATE TABLE IF NOT EXISTS socios (
  cnpj TEXT, nome TEXT, qualificacao TEXT, data_entrada TEXT,
  PRIMARY KEY (cnpj, nome, qualificacao)
);
CREATE TABLE IF NOT EXISTS cnaes_secundarios (
  cnpj TEXT, codigo TEXT, descricao TEXT, PRIMARY KEY (cnpj, codigo)
);
CREATE TABLE IF NOT EXISTS contratos (
  numero_controle_pncp TEXT PRIMARY KEY, cnpj_raiz TEXT, ni_fornecedor TEXT,
  fornecedor TEXT, orgao_cnpj TEXT, orgao_nome TEXT, uf TEXT, objeto TEXT,
  valor_inicial REAL, valor_global REAL, data_assinatura TEXT,
  vigencia_inicio TEXT, vigencia_fim TEXT, ano INTEGER, coletado_em TEXT, bruto_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_contratos_raiz ON contratos (cnpj_raiz);
"""


# ---------- utilidades ----------
def limpar(cnpj):
    return re.sub(r"\D", "", cnpj or "")


def cnpj_valido(cnpj):
    c = limpar(cnpj)
    if len(c) != 14 or len(set(c)) == 1:
        return False

    def dv(base):
        pesos = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
        if len(base) == 13:
            pesos = [6] + pesos
        s = sum(int(d) * p for d, p in zip(base, pesos))
        r = s % 11
        return "0" if r < 2 else str(11 - r)

    d1 = dv(c[:12])
    d2 = dv(c[:12] + d1)
    return c[12:] == d1 + d2


def normalizar(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", t.upper()).split())


def agora():
    return datetime.now().isoformat(timespec="seconds")


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def http_get_json(url, retries=4, timeout=40):
    """GET que devolve JSON. 404 e 204 devolvem None. Repete em 429 e 5xx."""
    espera = 2
    for tentativa in range(1, retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                corpo = r.read().decode("utf-8")
                if r.status == 204 or not corpo.strip():
                    return None
                return json.loads(corpo)
        except urllib.error.HTTPError as e:
            if e.code in (404, 204):
                return None
            if e.code in (429, 500, 502, 503, 504) and tentativa < retries:
                log(f"  HTTP {e.code}, nova tentativa em {espera}s")
                time.sleep(espera)
                espera *= 2
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            if tentativa < retries:
                log(f"  erro de rede ({e}), nova tentativa em {espera}s")
                time.sleep(espera)
                espera *= 2
                continue
            raise
    return None


def janelas_mensais(ini, fim):
    atual = ini
    while atual <= fim:
        proximo_mes = (atual.replace(day=1) + timedelta(days=32)).replace(day=1)
        yield atual, min(fim, proximo_mes - timedelta(days=1))
        atual = proximo_mes


# ---------- cadastro ----------
def coletar_cadastro(cnpj):
    return http_get_json(BRASILAPI.format(cnpj=cnpj))


def salvar_cadastro(con, cnpj, d):
    ender = " ".join(str(d.get(k) or "") for k in ("descricao_tipo_de_logradouro", "logradouro", "numero")).strip()
    con.execute(
        """INSERT INTO empresa VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(cnpj) DO UPDATE SET razao_social=excluded.razao_social,
             nome_fantasia=excluded.nome_fantasia, situacao=excluded.situacao,
             data_abertura=excluded.data_abertura, capital_social=excluded.capital_social,
             porte=excluded.porte, natureza_juridica=excluded.natureza_juridica,
             cnae_principal=excluded.cnae_principal, cnae_principal_desc=excluded.cnae_principal_desc,
             municipio=excluded.municipio, uf=excluded.uf, logradouro=excluded.logradouro,
             email=excluded.email, telefone=excluded.telefone,
             coletado_em=excluded.coletado_em, bruto_json=excluded.bruto_json""",
        (cnpj, d.get("razao_social"), d.get("nome_fantasia"), d.get("descricao_situacao_cadastral"),
         d.get("data_inicio_atividade"), d.get("capital_social"), d.get("porte") or d.get("descricao_porte"),
         d.get("natureza_juridica"), str(d.get("cnae_fiscal") or ""), d.get("cnae_fiscal_descricao"),
         d.get("municipio"), d.get("uf"), ender, d.get("email"), d.get("ddd_telefone_1"),
         agora(), json.dumps(d, ensure_ascii=False)),
    )
    for s in d.get("qsa") or []:
        con.execute("INSERT OR REPLACE INTO socios VALUES (?,?,?,?)",
                    (cnpj, s.get("nome_socio"), s.get("qualificacao_socio"), s.get("data_entrada_sociedade")))
    for c in d.get("cnaes_secundarios") or []:
        con.execute("INSERT OR REPLACE INTO cnaes_secundarios VALUES (?,?,?)",
                    (cnpj, str(c.get("codigo")), c.get("descricao")))
    con.commit()


# ---------- contratos (PNCP) ----------
def casa_fornecedor(c, cnpj, so_matriz, nomes=(), so_nome=False):
    """True se o contrato é do CNPJ (ou raiz) ou se a razão social contém um dos nomes."""
    ni = limpar(c.get("niFornecedor"))
    por_cnpj = (ni == cnpj if so_matriz else ni[:8] == cnpj[:8]) and not so_nome
    nome_forn = normalizar(c.get("nomeRazaoSocialFornecedor"))
    por_nome = any(n and n in nome_forn for n in nomes)
    return por_cnpj or por_nome


def salvar_contrato(con, c):
    org = c.get("orgaoEntidade") or {}
    uni = c.get("unidadeOrgao") or {}
    ni = limpar(c.get("niFornecedor"))
    con.execute(
        "INSERT OR REPLACE INTO contratos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (c.get("numeroControlePNCP"), ni[:8], ni, c.get("nomeRazaoSocialFornecedor"),
         limpar(org.get("cnpj")), org.get("razaoSocial"), uni.get("ufSigla"),
         c.get("objetoContrato"), c.get("valorInicial"), c.get("valorGlobal"),
         c.get("dataAssinatura"), c.get("dataVigenciaInicio"), c.get("dataVigenciaFim"),
         c.get("anoContrato"), agora(), json.dumps(c, ensure_ascii=False)),
    )


def coletar_contratos(con, cnpj, ini, fim, orgaos, tamanho, pausa, so_matriz, debug=False, nomes=(), so_nome=False):
    achados = 0
    for j_ini, j_fim in janelas_mensais(ini, fim):
        for orgao in (orgaos or [None]):
            pagina, total_paginas = 1, 1
            while pagina <= total_paginas:
                params = {"dataInicial": j_ini.strftime("%Y%m%d"), "dataFinal": j_fim.strftime("%Y%m%d"),
                          "pagina": pagina, "tamanhoPagina": tamanho}
                if orgao:
                    params["cnpjOrgao"] = orgao
                url = PNCP_CONTRATOS + "?" + urllib.parse.urlencode(params)
                resp = http_get_json(url)
                if debug:
                    log(f"  [debug] {url}")
                    if not resp:
                        log("  [debug] resposta vazia (sem contratos nesse filtro ou parâmetro recusado)")
                    else:
                        log(f"  [debug] totalRegistros={resp.get('totalRegistros')} totalPaginas={resp.get('totalPaginas')}")
                        for it in (resp.get("data") or [])[:3]:
                            log(f"  [debug] exemplo: fornecedor={it.get('niFornecedor')} "
                                f"{it.get('nomeRazaoSocialFornecedor')} valor={it.get('valorGlobal')} "
                                f"assinatura={it.get('dataAssinatura')}")
                if not resp:
                    break
                total_paginas = int(resp.get("totalPaginas") or 1)
                for c in resp.get("data") or []:
                    if casa_fornecedor(c, cnpj, so_matriz, nomes, so_nome):
                        salvar_contrato(con, c)
                        achados += 1
                        log(f"  >>> ENCONTRADO: {c.get('nomeRazaoSocialFornecedor')} | "
                            f"{(c.get('orgaoEntidade') or {}).get('razaoSocial')} | R$ {c.get('valorGlobal')}")
                con.commit()
                pagina += 1
                time.sleep(pausa)
            log(f"  {j_ini:%Y-%m} {orgao or 'todos os órgãos'}: acumulado {achados}")
    return achados


# ---------- saída ----------
def _filtro(con):
    con.create_function("norm", 1, normalizar)


def _cond_nome(nomes):
    return " OR ".join(["norm(fornecedor) LIKE ?"] * len(nomes)) if nomes else "0"


def _args_nome(nomes):
    return [f"%{n}%" for n in nomes]


def exportar_csv(con, cnpj, caminho, nomes=()):
    _filtro(con)
    cur = con.execute(
        """SELECT numero_controle_pncp, fornecedor, orgao_nome, uf, objeto, valor_global,
                  data_assinatura, vigencia_inicio, vigencia_fim FROM contratos
           WHERE cnpj_raiz=? OR """ + _cond_nome(nomes) + """ ORDER BY data_assinatura DESC""",
        (cnpj[:8], *_args_nome(nomes)))
    with open(caminho, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow([d[0] for d in cur.description])
        w.writerows(cur.fetchall())


def resumo(con, cnpj, nomes=()):
    _filtro(con)
    e = con.execute("SELECT razao_social, situacao, data_abertura, uf FROM empresa WHERE cnpj=?", (cnpj,)).fetchone()
    print("\n== Empresa ==")
    print(e if e else "(sem cadastro coletado)")
    print("\n== Contratos por órgão ==")
    for org, uf, n, tot in con.execute(
            """SELECT orgao_nome, uf, COUNT(*), SUM(valor_global) FROM contratos
               WHERE cnpj_raiz=? OR """ + _cond_nome(nomes) + """ GROUP BY orgao_nome, uf ORDER BY SUM(valor_global) DESC""",
            (cnpj[:8], *_args_nome(nomes))):
        print(f"{org} ({uf}): {n} contrato(s), R$ {tot or 0:,.2f}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cnpj")
    ap.add_argument("--db", default="empresas.db")
    ap.add_argument("--desde", default=(date.today() - timedelta(days=730)).isoformat(), help="AAAA-MM-DD")
    ap.add_argument("--ate", default=date.today().isoformat(), help="AAAA-MM-DD")
    ap.add_argument("--orgao", action="append", default=[], help="CNPJ de um órgão contratante (repetível)")
    ap.add_argument("--tamanho-pagina", type=int, default=50)
    ap.add_argument("--pausa", type=float, default=0.3, help="segundos entre chamadas")
    ap.add_argument("--so-matriz", action="store_true")
    ap.add_argument("--sem-cadastro", action="store_true")
    ap.add_argument("--sem-contratos", action="store_true")
    ap.add_argument("--csv", action="store_true", help="exporta contratos.csv")
    ap.add_argument("--nome", action="append", default=[], help="trecho da razão social do fornecedor (repetível)")
    ap.add_argument("--so-nome", action="store_true", help="casar apenas pelo nome, ignorando o CNPJ")
    ap.add_argument("--debug", action="store_true", help="mostra URL, totais e exemplos da resposta do PNCP")
    a = ap.parse_args(argv)

    cnpj = limpar(a.cnpj)
    if not cnpj_valido(cnpj):
        sys.exit(f"CNPJ inválido: {a.cnpj}")
    ini, fim = date.fromisoformat(a.desde), date.fromisoformat(a.ate)
    orgaos = [limpar(o) for o in a.orgao]
    nomes = [normalizar(n) for n in a.nome]

    con = sqlite3.connect(a.db)
    con.executescript(SCHEMA)

    if not a.sem_cadastro:
        log("Coletando cadastro (BrasilAPI)...")
        d = coletar_cadastro(cnpj)
        if d:
            salvar_cadastro(con, cnpj, d)
        else:
            log("  CNPJ não encontrado na BrasilAPI.")
    if not a.sem_contratos:
        if not orgaos:
            log("Aviso: sem --orgao o script varre todos os contratos do período. Pode demorar muito.")
        log("Coletando contratos (PNCP)...")
        n = coletar_contratos(con, cnpj, ini, fim, orgaos, a.tamanho_pagina, a.pausa, a.so_matriz, a.debug, nomes, a.so_nome)
        log(f"{n} contrato(s) encontrado(s).")
    if a.csv:
        exportar_csv(con, cnpj, "contratos.csv", nomes)
        log("contratos.csv gravado.")
    resumo(con, cnpj, nomes)
    con.close()


if __name__ == "__main__":
    main()
