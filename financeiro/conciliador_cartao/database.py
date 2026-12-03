import os
import sqlite3
import json
import re
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("CONCILIADOR_DATA_DIR", BASE_DIR))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_FILE = str(DATA_DIR / "conciliacao.db")
DB_PATH = DB_FILE


def conectar():
    return sqlite3.connect(DB_FILE, check_same_thread=False)


def init_db():
    conn = conectar()
    cursor = conn.cursor()

    # Tabela principal de faturas
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS faturas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome_arquivo TEXT,
            data_vencimento TEXT UNIQUE,
            valor_total REAL,
            status TEXT DEFAULT 'ABERTA',
            data_fechamento TEXT,
            dados_conciliados TEXT
        )
    """)

    # Garante coluna data_fechamento em bancos legados
    try:
        cursor.execute("ALTER TABLE faturas ADD COLUMN data_fechamento TEXT")
    except sqlite3.OperationalError:
        pass

    # Tabela de compradores e e-mails corporativos
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS compradores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE,
            nome TEXT
        )
    """)

    # Tabela de assinaturas e contratos recorrentes
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS recorrencias (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tipo_recorrencia TEXT,
            fornecedor_padrao TEXT,
            valor_esperado REAL,
            comprador TEXT,
            observacao TEXT
        )
    """)

    # Tabela de histórico de confrontos com o ERP/CHB
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS confrontos (
            vencimento TEXT PRIMARY KEY,
            data_salvamento TEXT,
            resultado_json TEXT
        )
    """)

    conn.commit()
    conn.close()


# ==========================================================
# FUNÇÕES DE FATURAS E CONCILIAÇÃO
# ==========================================================
def salvar_fatura(nome_arquivo, data_vencimento, valor_total, lancamentos):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    dados_json = json.dumps(lancamentos, ensure_ascii=False)

    cursor.execute(
        """
        INSERT INTO faturas (nome_arquivo, data_vencimento, valor_total, status, dados_conciliados)
        VALUES (?, ?, ?, 'ABERTA', ?)
        ON CONFLICT(data_vencimento) DO UPDATE SET
            nome_arquivo = excluded.nome_arquivo,
            valor_total = excluded.valor_total,
            dados_conciliados = excluded.dados_conciliados
    """,
        (nome_arquivo, str(data_vencimento).strip(), float(valor_total), dados_json),
    )

    conn.commit()
    conn.close()


def carregar_fatura(data_vencimento):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT status, dados_conciliados FROM faturas WHERE data_vencimento = ?",
        (str(data_vencimento).strip(),),
    )
    row = cursor.fetchone()
    conn.close()

    if row and row[1]:
        try:
            return row[0], json.loads(row[1])
        except Exception:
            return row[0], []
    return None, None


def fechar_fatura(data_vencimento, lancamentos):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    dados_json = json.dumps(lancamentos, ensure_ascii=False)
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")

    cursor.execute(
        """
        UPDATE faturas
        SET status = 'FECHADA',
            data_fechamento = ?,
            dados_conciliados = ?
        WHERE data_vencimento = ?
    """,
        (agora, dados_json, str(data_vencimento).strip()),
    )

    conn.commit()
    conn.close()


def reabrir_fatura(data_vencimento):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE faturas
        SET status = 'ABERTA',
            data_fechamento = NULL
        WHERE data_vencimento = ?
    """,
        (str(data_vencimento).strip(),),
    )
    conn.commit()
    conn.close()


def listar_faturas():
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, nome_arquivo, data_vencimento, valor_total, status, data_fechamento
        FROM faturas
        ORDER BY id DESC
    """)
    rows = cursor.fetchall()
    conn.close()
    return rows


def excluir_fatura(fatura_id):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM faturas WHERE id = ?", (int(fatura_id),))
    conn.commit()
    conn.close()


# ==========================================================
# HISTÓRICO DE PARCELAS (MÊS ANTERIOR E PARCELA 01)
# ==========================================================
def _normalizar_base_fornecedor(nome):
    txt = str(nome or "").upper().strip()
    txt = re.sub(r"\*?\s*PARC(?:ELA)?\s*\d{1,2}\s*/\s*\d{1,2}.*$", "", txt)
    txt = re.sub(r"\b(?:AUTO)?\d{1,2}D\d{1,2}\b.*$", "", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _parse_vencimento_dt(venc_str):
    try:
        return datetime.strptime(str(venc_str).strip(), "%d/%m/%Y")
    except Exception:
        return datetime.min


def buscar_historico_parcela_anterior(
    fornecedor_atual, valor_atual, vencimento_atual_str, data_compra_str=""
):
    faturas = listar_faturas()
    if not faturas:
        return None

    dt_atual = _parse_vencimento_dt(vencimento_atual_str)
    base_forn_atual = _normalizar_base_fornecedor(fornecedor_atual)
    if not base_forn_atual:
        return None

    faturas_anteriores = []
    for f in faturas:
        venc_f = f[2]
        dt_f = _parse_vencimento_dt(venc_f)
        if dt_atual != datetime.min and dt_f < dt_atual:
            faturas_anteriores.append((dt_f, venc_f))

    faturas_anteriores.sort(key=lambda x: x[0], reverse=True)

    for _, venc_ant in faturas_anteriores:
        _, itens_ant = carregar_fatura(venc_ant)
        if not itens_ant:
            continue

        for it_ant in itens_ant:
            if str(it_ant.get("status", "")).upper().strip() != "CONCILIADO":
                continue

            forn_ant = it_ant.get("fornecedor") or it_ant.get("descricao", "")
            base_forn_ant = _normalizar_base_fornecedor(forn_ant)

            mesmo_fornecedor = (
                base_forn_atual == base_forn_ant
                or (len(base_forn_atual) >= 5 and base_forn_atual in base_forn_ant)
                or (len(base_forn_ant) >= 5 and base_forn_ant in base_forn_atual)
            )
            mesmo_valor = (
                abs(float(it_ant.get("valor", 0.0)) - float(valor_atual)) < 0.15
            )
            mesma_data_compra = (
                bool(data_compra_str)
                and str(it_ant.get("data_fatura", "")).strip()
                == str(data_compra_str).strip()
            )

            if mesmo_fornecedor and (mesmo_valor or mesma_data_compra):
                return {
                    "vencimento_origem": venc_ant,
                    "comprador": it_ant.get("comprador", "Não identificado"),
                    "tipo": it_ant.get("tipo", "Fiscal (Parcela Recorrente)"),
                    "anexos_nf": it_ant.get("anexos_nf", []),
                    "numeros_nf": it_ant.get("numeros_nf", []),
                    "email_remetente": it_ant.get("email_remetente", ""),
                }

    return None


def buscar_nf_parcela_1(fornecedor_atual):
    base_atual = _normalizar_base_fornecedor(fornecedor_atual)
    if not base_atual:
        return [], "Não identificado"

    for f in listar_faturas():
        _, itens = carregar_fatura(f[2])
        if not itens:
            continue
        for it in itens:
            forn_it = it.get("fornecedor") or it.get("descricao", "")
            if _normalizar_base_fornecedor(forn_it) == base_atual:
                anexos = it.get("anexos_nf", [])
                if anexos:
                    return anexos, it.get("comprador", "Não identificado")

    return [], "Não identificado"


# ==========================================================
# FUNÇÕES DE COMPRADORES / E-MAILS
# ==========================================================
def salvar_comprador(email, nome):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    email_limpo = str(email).strip().lower()
    nome_limpo = str(nome).strip()

    cursor.execute(
        """
        INSERT INTO compradores (email, nome)
        VALUES (?, ?)
        ON CONFLICT(email) DO UPDATE SET nome = excluded.nome
    """,
        (email_limpo, nome_limpo),
    )

    conn.commit()
    conn.close()


def listar_compradores():
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute("SELECT email, nome FROM compradores ORDER BY nome ASC")
    rows = cursor.fetchall()
    conn.close()
    return {r[0]: r[1] for r in rows}


def listar_compradores_detalhado():
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute("SELECT id, email, nome FROM compradores ORDER BY id ASC")
    rows = cursor.fetchall()
    conn.close()
    return rows


def excluir_comprador(comprador_id):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM compradores WHERE id = ?", (int(comprador_id),))
    conn.commit()
    conn.close()


# ==========================================================
# FUNÇÕES DE ASSINATURAS E CONTRATOS (RECORRÊNCIAS)
# ==========================================================
def salvar_recorrencia(tipo, fornecedor, valor, comprador="Empresa", obs=""):
    init_db()
    conn = conectar()
    cursor = conn.cursor()

    forn_limpo = str(fornecedor).strip()
    tipo_limpo = str(tipo).strip()
    comp_limpo = str(comprador).strip() or "Empresa"

    # Só considera duplicada se tiver mesmo fornecedor, mesmo tipo, mesmo valor E mesma observação de origem
    cursor.execute(
        """
        SELECT id FROM recorrencias
        WHERE UPPER(fornecedor_padrao) = UPPER(?)
          AND UPPER(tipo_recorrencia) = UPPER(?)
          AND ABS(valor_esperado - ?) < 0.05
          AND UPPER(comprador) = UPPER(?)
          AND observacao = ?
    """,
        (forn_limpo, tipo_limpo, float(valor), comp_limpo, obs),
    )
    existente = cursor.fetchone()

    if existente:
        cursor.execute(
            """
            UPDATE recorrencias
            SET valor_esperado = ?, comprador = ?, observacao = ?
            WHERE id = ?
        """,
            (float(valor), comp_limpo, obs, existente[0]),
        )
    else:
        cursor.execute(
            """
            INSERT INTO recorrencias (tipo_recorrencia, fornecedor_padrao, valor_esperado, comprador, observacao)
            VALUES (?, ?, ?, ?, ?)
        """,
            (tipo_limpo, forn_limpo, float(valor), comp_limpo, obs),
        )

    conn.commit()
    conn.close()


def listar_recorrencias():
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, tipo_recorrencia, fornecedor_padrao, valor_esperado, comprador, observacao
        FROM recorrencias
        ORDER BY id ASC
    """)
    rows = cursor.fetchall()
    conn.close()
    return rows


def excluir_recorrencia(recorrencia_id):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM recorrencias WHERE id = ?", (int(recorrencia_id),))
    conn.commit()
    conn.close()


# ==========================================================
# FUNÇÕES DE CONFRONTO DE RELATÓRIO (CHB / ERP)
# ==========================================================
def salvar_confronto(vencimento, resultado_lista):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    agora = datetime.now().strftime("%d/%m/%Y %H:%M")
    res_json = json.dumps(resultado_lista, ensure_ascii=False)

    cursor.execute(
        """
        INSERT INTO confrontos (vencimento, data_salvamento, resultado_json)
        VALUES (?, ?, ?)
        ON CONFLICT(vencimento) DO UPDATE SET
            data_salvamento = excluded.data_salvamento,
            resultado_json = excluded.resultado_json
    """,
        (str(vencimento).strip(), agora, res_json),
    )

    conn.commit()
    conn.close()


def carregar_confronto(vencimento):
    init_db()
    conn = conectar()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT data_salvamento, resultado_json FROM confrontos WHERE vencimento = ?",
        (str(vencimento).strip(),),
    )
    row = cursor.fetchone()
    conn.close()

    if row and row[1]:
        try:
            return row[0], json.loads(row[1])
        except Exception:
            return row[0], []
    return None, None
