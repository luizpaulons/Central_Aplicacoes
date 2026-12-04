import streamlit as st
import pandas as pd
import pyodbc
import re
import os
from pathlib import Path
from datetime import datetime
from pypdf import PdfReader
from dotenv import load_dotenv

# Carrega o .env da pasta atual ou da pasta raiz 'Central'
load_dotenv()
caminho_env_raiz = Path(__file__).resolve().parent.parent.parent / ".env"
if caminho_env_raiz.exists():
    load_dotenv(dotenv_path=caminho_env_raiz)
else:
    caminho_env_alt = Path(__file__).resolve().parent.parent / ".env"
    if caminho_env_alt.exists():
        load_dotenv(dotenv_path=caminho_env_alt)


# -------------------------------------------------------------
# CONEXÃO COM O BANCO DE DADOS (VIA .ENV)
# -------------------------------------------------------------
def get_connection():
    cfg = {
        "dialect": os.getenv("DB_DIALECT", "mssql"),
        "driver": os.getenv("DB_DRIVER", "ODBC Driver 18 for SQL Server"),
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", 1433)),
        "database": os.getenv("DB_NAME", "CHB"),
        "username": os.getenv("DB_USER", ""),
        "password": os.getenv("DB_PASS", ""),
    }

    host = cfg.get("host") or "localhost"
    port = cfg.get("port", 1433)
    server_str = f"{host},{port}" if port else host

    drivers_disponiveis = pyodbc.drivers()
    driver_solicitado = cfg.get("driver", "").replace("+", " ").strip()

    driver_escolhido = None
    if driver_solicitado and driver_solicitado in drivers_disponiveis:
        driver_escolhido = f"{{{driver_solicitado}}}"
    else:
        for d in [
            "ODBC Driver 18 for SQL Server",
            "ODBC Driver 17 for SQL Server",
            "SQL Server Native Client 11.0",
            "SQL Server",
        ]:
            if d in drivers_disponiveis:
                driver_escolhido = f"{{{d}}}"
                break

    if not driver_escolhido:
        raise RuntimeError(
            f"Nenhum driver compatível com SQL Server encontrado. Drivers instalados: {drivers_disponiveis}"
        )

    conn_str = (
        f"DRIVER={driver_escolhido};"
        f"SERVER={server_str};"
        f"DATABASE={cfg['database']};"
        f"UID={cfg['username']};"
        f"PWD={cfg['password']};"
    )
    if "ODBC Driver" in driver_escolhido:
        conn_str += "TrustServerCertificate=yes;"

    return pyodbc.connect(conn_str)


# -------------------------------------------------------------
# FUNÇÕES DE BANCO DE DADOS
# -------------------------------------------------------------
def gerar_clausula_order_by(codigos: list[str]) -> str:
    """Gera o CASE WHEN no SQL Server para manter exatamente a ordem da lista de entrada."""
    casos = [f"WHEN '{cod}' THEN {idx}" for idx, cod in enumerate(codigos)]
    return f"CASE co13CodPro {' '.join(casos)} ELSE {len(codigos)} END"


def buscar_dados_banco(codigos: list[str]) -> pd.DataFrame:
    if not codigos:
        return pd.DataFrame()

    codigos_formatados = ", ".join(f"'{c}'" for c in codigos)
    order_by_sql = gerar_clausula_order_by(codigos)

    query = f"""
    SELECT 
        co13CodPro, 
        co13descri, 
        co13Bloq, 
        co13PCoMax, 
        co13PCoMin, 
        co13UlCus1, 
        co13UlCus2,
        co13UlCus3,
        co13UlCus4
    FROM CO13T
    WHERE co13Emp06 = 1
      AND co13CodPro IN ({codigos_formatados})
    ORDER BY {order_by_sql};
    """
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(query)
        colunas = [col[0].strip() for col in cursor.description]
        registros = cursor.fetchall()

        dados = []
        for row in registros:
            linha_dict = dict(zip(colunas, row))
            linha_dict["Selecionar"] = True
            linha_dict["co13CodPro"] = str(linha_dict.get("co13CodPro", "")).strip()
            linha_dict["co13descri"] = str(linha_dict.get("co13descri", "")).strip()
            linha_dict["co13Bloq"] = (
                str(linha_dict.get("co13Bloq", "N")).strip().upper()
            )
            linha_dict["co13PCoMax"] = float(linha_dict.get("co13PCoMax") or 0.0)
            linha_dict["co13PCoMin"] = float(linha_dict.get("co13PCoMin") or 0.0)
            linha_dict["co13UlCus1"] = float(linha_dict.get("co13UlCus1") or 0.0)
            linha_dict["co13UlCus2"] = float(linha_dict.get("co13UlCus2") or 0.0)
            linha_dict["co13UlCus3"] = float(linha_dict.get("co13UlCus3") or 0.0)
            linha_dict["co13UlCus4"] = float(linha_dict.get("co13UlCus4") or 0.0)
            dados.append(linha_dict)

        df = pd.DataFrame(dados)
        if not df.empty:
            # Garante a ordenação exata conforme a lista de códigos importada/colada
            ordem_map = {cod: idx for idx, cod in enumerate(codigos)}
            df["_ordem_entrada"] = df["co13CodPro"].map(ordem_map).fillna(len(codigos))
            df = (
                df.sort_values("_ordem_entrada")
                .drop(columns=["_ordem_entrada"])
                .reset_index(drop=True)
            )

            cols_ordem = [
                "Selecionar",
                "co13CodPro",
                "co13descri",
                "co13Bloq",
                "co13PCoMax",
                "co13PCoMin",
                "co13UlCus1",
                "co13UlCus2",
                "co13UlCus3",
                "co13UlCus4",
            ]
            df = df[cols_ordem]
        return df


def gravar_alteracoes_banco(comandos_update: list[str]):
    with get_connection() as conn:
        cursor = conn.cursor()
        try:
            for sql in comandos_update:
                cursor.execute(sql)
            conn.commit()
            return True, None
        except Exception as e:
            conn.rollback()
            return False, str(e)


# -------------------------------------------------------------
# FUNÇÕES DE EXTRAÇÃO DE CÓDIGOS
# -------------------------------------------------------------
def extrair_codigos_de_texto(texto: str) -> list[str]:
    if not texto:
        return []
    linhas = texto.splitlines()
    codigos = []
    padrao_inicio = re.compile(r"^\s*(\d{5,8})\b")
    for linha in linhas:
        match = padrao_inicio.match(linha)
        if match:
            codigos.append(match.group(1))
    if not codigos:
        codigos = re.findall(r"\b\d{5,8}\b", texto)
    # dict.fromkeys preserva a ordem exata da inserção removendo duplicatas
    return list(dict.fromkeys(codigos))


def extrair_codigos_arquivo(uploaded_file) -> list[str]:
    nome = uploaded_file.name.lower()
    codigos = []
    try:
        if nome.endswith((".xlsx", ".xls", ".ods", ".odf")):
            df = pd.read_excel(uploaded_file, header=None)
            for col in df.columns:
                amostra = df[col].dropna().astype(str)
                encontrados = [
                    re.search(r"^\d{5,8}$", str(val).strip()).group(0)
                    for val in amostra
                    if re.search(r"^\d{5,8}$", str(val).strip())
                ]
                if len(encontrados) >= max(1, int(len(amostra) * 0.4)):
                    codigos.extend(encontrados)
                    break
        elif nome.endswith(".pdf"):
            reader = PdfReader(uploaded_file)
            texto_completo = "".join(
                [(page.extract_text() or "") + "\n" for page in reader.pages]
            )
            codigos = extrair_codigos_de_texto(texto_completo)
        elif nome.endswith((".txt", ".csv")):
            conteudo = uploaded_file.read().decode("utf-8", errors="ignore")
            codigos = extrair_codigos_de_texto(conteudo)
    except Exception as e:
        st.error(f"Erro ao processar arquivo: {e}")
    return list(dict.fromkeys(codigos))


# -------------------------------------------------------------
# FUNÇÃO DE MONTAGEM DE ALTERAÇÕES
# -------------------------------------------------------------
def montar_alteracoes(
    df_orig,
    df_fim,
    alt_bloq,
    alt_max,
    alt_min,
    alt_cus1,
    alt_cus2,
    alt_cus3,
    alt_cus4,
    sincronizar_precos,
    sincronizar_custos,
    sincronizar_custos_sconv,
):
    updates_sql = []
    linhas_log = []
    resumo_mudancas = []
    total_alterados = 0

    for _, row_fim in df_fim.iterrows():
        if not row_fim["Selecionar"]:
            continue

        orig_filtro = df_orig.loc[df_orig["co13CodPro"] == row_fim["co13CodPro"]]
        if orig_filtro.empty:
            continue
        row_orig = orig_filtro.iloc[0]

        sets = []
        mudancas = []

        if alt_bloq and str(row_fim["co13Bloq"]) != str(row_orig["co13Bloq"]):
            sets.append(f"co13Bloq = '{row_fim['co13Bloq']}'")
            mudancas.append(
                f"Bloqueado: De [{row_orig['co13Bloq']}] Para [{row_fim['co13Bloq']}]"
            )

        if alt_max and float(row_fim["co13PCoMax"]) != float(row_orig["co13PCoMax"]):
            sets.append(f"co13PCoMax = {row_fim['co13PCoMax']:.2f}")
            mudancas.append(
                f"Preço Máximo: De [{row_orig['co13PCoMax']:.2f}] Para [{row_fim['co13PCoMax']:.2f}]"
            )

        if (alt_min or sincronizar_precos) and float(row_fim["co13PCoMin"]) != float(
            row_orig["co13PCoMin"]
        ):
            sets.append(f"co13PCoMin = {row_fim['co13PCoMin']:.2f}")
            mudancas.append(
                f"Preço Mínimo: De [{row_orig['co13PCoMin']:.2f}] Para [{row_fim['co13PCoMin']:.2f}]"
            )

        if alt_cus1 and float(row_fim["co13UlCus1"]) != float(row_orig["co13UlCus1"]):
            sets.append(f"co13UlCus1 = {row_fim['co13UlCus1']:.2f}")
            mudancas.append(
                f"Último Custo: De [{row_orig['co13UlCus1']:.2f}] Para [{row_fim['co13UlCus1']:.2f}]"
            )

        if (alt_cus2 or sincronizar_custos) and float(row_fim["co13UlCus2"]) != float(
            row_orig["co13UlCus2"]
        ):
            sets.append(f"co13UlCus2 = {row_fim['co13UlCus2']:.2f}")
            mudancas.append(
                f"Último Valor Pago: De [{row_orig['co13UlCus2']:.2f}] Para [{row_fim['co13UlCus2']:.2f}]"
            )

        if alt_cus3 and float(row_fim["co13UlCus3"]) != float(row_orig["co13UlCus3"]):
            sets.append(f"co13UlCus3 = {row_fim['co13UlCus3']:.2f}")
            mudancas.append(
                f"Último Custo s/ Conversão: De [{row_orig['co13UlCus3']:.2f}] Para [{row_fim['co13UlCus3']:.2f}]"
            )

        if (alt_cus4 or sincronizar_custos_sconv) and float(
            row_fim["co13UlCus4"]
        ) != float(row_orig["co13UlCus4"]):
            sets.append(f"co13UlCus4 = {row_fim['co13UlCus4']:.2f}")
            mudancas.append(
                f"Último Valor Pago s/ Conversão: De [{row_orig['co13UlCus4']:.2f}] Para [{row_fim['co13UlCus4']:.2f}]"
            )

        if sets:
            total_alterados += 1
            cmd_sql = f"UPDATE CO13T SET {', '.join(sets)} WHERE co13Emp06 = 1 AND co13CodPro = '{row_fim['co13CodPro']}';"
            updates_sql.append(cmd_sql)

            linhas_log.append(
                f"\nProduto: {row_fim['co13CodPro']} - {row_fim['co13descri']}"
            )
            for m in mudancas:
                linhas_log.append(f"  • {m}")
            linhas_log.append(f"  SQL: {cmd_sql}")

            resumo_mudancas.append(
                {
                    "Código": row_fim["co13CodPro"],
                    "Descrição": row_fim["co13descri"],
                    "Alterações": " | ".join(mudancas),
                }
            )

    return updates_sql, linhas_log, resumo_mudancas, total_alterados


# -------------------------------------------------------------
# MODAL DE CONFIRMAÇÃO DE GRAVAÇÃO
# -------------------------------------------------------------
@st.dialog("⚠️ Confirmação de Gravação no Banco de Dados", width="large")
def confirmar_gravacao_dialog(
    updates_sql, linhas_log, resumo_mudancas, total_alterados
):
    st.write(
        f"Você está prestes a atualizar **{total_alterados} produto(s)** na tabela `CO13T` (Empresa 1)."
    )
    st.warning(
        "Confira abaixo a lista detalhada do que será alterado antes de confirmar a execução:"
    )

    df_resumo = pd.DataFrame(resumo_mudancas)
    st.dataframe(df_resumo, use_container_width=True, hide_index=True)

    col_conf1, col_conf2 = st.columns(2)

    with col_conf1:
        if st.button(
            "✅ Sim, Gravar Alterações Agora", type="primary", use_container_width=True
        ):
            timestamp_nome = datetime.now().strftime("%Y%m%d%H%M")
            timestamp_log = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

            cabecalho_log = (
                [
                    "LOG DE ALTERAÇÕES - CO13T",
                    f"Data/Hora: {timestamp_log}",
                    "Empresa: 1",
                    "=" * 60,
                ]
                + linhas_log
                + [
                    "\n" + "=" * 60,
                    f"Total de registros alterados: {total_alterados}",
                ]
            )

            with st.spinner("Gravando alterações no banco de dados..."):
                sucesso, erro = gravar_alteracoes_banco(updates_sql)

            if sucesso:
                pasta_logs = Path(__file__).resolve().parent / "logs"
                pasta_logs.mkdir(parents=True, exist_ok=True)
                caminho_arquivo_log = pasta_logs / f"{timestamp_nome}.txt"
                with open(caminho_arquivo_log, "w", encoding="utf-8") as f:
                    f.write("\n".join(cabecalho_log))

                st.session_state["msg_sucesso"] = (
                    f"✓ {total_alterados} registro(s) gravado(s) com sucesso no SQL Server! (Log salvo em: {caminho_arquivo_log})"
                )
                st.session_state["conteudo_log"] = "\n".join(cabecalho_log)
                st.session_state["conteudo_sql_exec"] = (
                    "BEGIN TRANSACTION;\n\n" + "\n".join(updates_sql) + "\n\nCOMMIT;"
                )
                st.session_state["log_filename"] = f"{timestamp_nome}.txt"
                st.session_state["sql_filename"] = f"update_{timestamp_nome}.sql"
                st.session_state["df_original"] = st.session_state["df_editado"].copy()
                st.session_state["script_sql_previo"] = None
                st.rerun()
            else:
                st.error(f"Erro ao gravar no banco: {erro}. Rollback realizado.")

    with col_conf2:
        if st.button("❌ Cancelar", use_container_width=True):
            st.rerun()


# -------------------------------------------------------------
# INICIALIZAÇÃO DE ESTADO
# -------------------------------------------------------------
if "codigos_texto" not in st.session_state:
    st.session_state["codigos_texto"] = ""
if "df_editado" not in st.session_state:
    st.session_state["df_editado"] = None
if "df_original" not in st.session_state:
    st.session_state["df_original"] = None
if "script_sql_previo" not in st.session_state:
    st.session_state["script_sql_previo"] = None


# -------------------------------------------------------------
# CORPO DA PÁGINA OPERACIONAL
# -------------------------------------------------------------
col_titulo, col_voltar = st.columns([4, 1])
with col_titulo:
    st.title("📦 Manutenção em Lote - Tabela CO13T")
with col_voltar:
    st.write("")
    st.page_link(
        "compras/liberacao_produtos/liberacao_produtos.py",
        label="⬅️ Voltar ao Início",
        icon="📖",
    )

if "msg_sucesso" in st.session_state:
    st.success(st.session_state["msg_sucesso"])
    c_d1, c_d2 = st.columns(2)
    c_d1.download_button(
        label="📄 Baixar Arquivo de Log (.txt)",
        data=st.session_state["conteudo_log"],
        file_name=st.session_state["log_filename"],
        mime="text/plain",
    )
    c_d2.download_button(
        label="💾 Baixar Query UPDATE Executada (.sql)",
        data=st.session_state["conteudo_sql_exec"],
        file_name=st.session_state["sql_filename"],
        mime="text/plain",
    )
    st.text_area("Prévia do Log Gerado:", st.session_state["conteudo_log"], height=160)
    del st.session_state["msg_sucesso"]

st.subheader("1. Importação de Códigos")
col_in1, col_in2 = st.columns([1, 1])

with col_in1:
    arquivo = st.file_uploader(
        "Importar Arquivo (PDF, Excel XLSX/ODS, TXT):",
        type=["pdf", "xlsx", "xls", "ods", "odf", "txt", "csv"],
    )
    if arquivo is not None:
        codigos_lidos = extrair_codigos_arquivo(arquivo)
        if codigos_lidos:
            st.session_state["codigos_texto"] = "\n".join(codigos_lidos)
            st.success(f"✓ {len(codigos_lidos)} códigos encontrados no arquivo!")

with col_in2:
    texto_codigos = st.text_area(
        "Códigos (colados do Excel/PDF ou manuais):",
        value=st.session_state["codigos_texto"],
        height=130,
        placeholder="Cole a lista de códigos aqui...",
    )
    st.session_state["codigos_texto"] = texto_codigos

codigos_finais = extrair_codigos_de_texto(st.session_state["codigos_texto"])

if codigos_finais:
    st.divider()
    codigos_sql_formatados = ", ".join(f"'{c}'" for c in codigos_finais)
    order_by_select = gerar_clausula_order_by(codigos_finais)

    sql_select = (
        "SELECT co13CodPro, co13descri, co13Bloq, co13PCoMax, co13PCoMin, "
        "co13UlCus1, co13UlCus2, co13UlCus3, co13UlCus4\n"
        f"FROM CO13T\nWHERE co13Emp06 = 1\nAND co13CodPro IN ({codigos_sql_formatados})\n"
        f"ORDER BY {order_by_select};"
    )

    with st.expander("🔍 Ver Query SELECT"):
        st.code(sql_select, language="sql")
        st.download_button(
            label="⬇️ Baixar SELECT (.sql)",
            data=sql_select,
            file_name=f"select_produtos_{datetime.now().strftime('%Y%m%d%H%M')}.sql",
            mime="text/plain",
        )

    if st.button("Executar Consulta no Banco de Dados", type="primary"):
        with st.spinner("Buscando registros no SQL Server..."):
            try:
                df_carregado = buscar_dados_banco(codigos_finais)
                if df_carregado.empty:
                    st.warning(
                        "Nenhum produto correspondente foi encontrado na base CO13T (Empresa 1)."
                    )
                else:
                    st.session_state["df_original"] = df_carregado.copy()
                    st.session_state["df_editado"] = df_carregado.copy()
                    st.session_state["script_sql_previo"] = None
                    st.success(
                        f"✓ {len(df_carregado)} produto(s) carregado(s) com sucesso!"
                    )
            except Exception as e:
                st.error(f"Erro ao consultar o banco de dados: {e}")

if (
    st.session_state["df_editado"] is not None
    and not st.session_state["df_editado"].empty
):
    st.divider()
    st.subheader("2. Parâmetros de Alteração e Grid")

    st.markdown("**1. Selecione quais campos você deseja alterar:**")
    c1, c2, c3, c4 = st.columns(4)
    alt_bloq = c1.checkbox("Bloqueado (co13Bloq)", value=False)
    alt_max = c2.checkbox("Preço Máx (co13PCoMax)", value=False)
    alt_min = c3.checkbox("Preço Mín (co13PCoMin)", value=False)
    alt_cus1 = c4.checkbox("Últ. Custo (co13UlCus1)", value=False)

    c5, c6, c7, _ = st.columns(4)
    alt_cus2 = c5.checkbox("Últ. Valor Pago (co13UlCus2)", value=False)
    alt_cus3 = c6.checkbox("Últ. Custo s/ Conv. (co13UlCus3)", value=False)
    alt_cus4 = c7.checkbox("Últ. Valor Pago s/ Conv. (co13UlCus4)", value=False)

    st.markdown("**2. Regras de sincronização:**")
    sync1, sync2, sync3 = st.columns(3)

    pode_sync_precos = alt_max and alt_min
    sincronizar_precos = (
        sync1.toggle(
            "Preço Mínimo = Preço Máximo",
            value=pode_sync_precos,
            disabled=not pode_sync_precos,
            help="Requer que 'Preço Máx' e 'Preço Mín' estejam ambos marcados acima.",
        )
        if pode_sync_precos
        else False
    )

    pode_sync_custos = alt_cus1 and alt_cus2
    sincronizar_custos = (
        sync2.toggle(
            "Último Custo = Último Valor Pago",
            value=pode_sync_custos,
            disabled=not pode_sync_custos,
            help="Requer que 'Últ. Custo' e 'Últ. Valor Pago' estejam ambos marcados acima.",
        )
        if pode_sync_custos
        else False
    )

    pode_sync_custos_sconv = alt_cus3 and alt_cus4
    sincronizar_custos_sconv = (
        sync3.toggle(
            "Últ. Custo s/ Conv. = Últ. Valor Pago s/ Conv.",
            value=pode_sync_custos_sconv,
            disabled=not pode_sync_custos_sconv,
            help="Requer que 'Últ. Custo s/ Conv.' e 'Últ. Valor Pago s/ Conv.' estejam ambos marcados acima.",
        )
        if pode_sync_custos_sconv
        else False
    )

    with st.expander(
        "⚡ Preenchimento Rápido em Lote (Aplicar em todos os itens selecionados)",
        expanded=True,
    ):
        st.caption(
            "Apenas os campos marcados acima estão liberados para preenchimento."
        )

        # Linha 1 do Lote: Bloqueado, Preço Máx, Preço Mín
        bl_r1_c1, bl_r1_c2, bl_r1_c3 = st.columns(3)

        desbloquear_lote = bl_r1_c1.checkbox(
            "Mudar Bloqueado para 'N'", value=alt_bloq, disabled=not alt_bloq
        )

        lote_pmax = bl_r1_c2.number_input(
            "Preço Máximo (R$)",
            min_value=0.0,
            step=0.5,
            value=0.0,
            disabled=not alt_max,
        )

        val_default_pmin = lote_pmax if (sincronizar_precos and alt_max) else 0.0
        lote_pmin = bl_r1_c3.number_input(
            "Preço Mínimo (R$)",
            min_value=0.0,
            step=0.5,
            value=val_default_pmin if (sincronizar_precos and alt_max) else 0.0,
            disabled=not alt_min or sincronizar_precos,
        )
        if sincronizar_precos and alt_max:
            lote_pmin = lote_pmax

        # Linha 2 do Lote: Custos 1, 2, 3 e 4
        bl_r2_c1, bl_r2_c2, bl_r2_c3, bl_r2_c4 = st.columns(4)

        lote_cus1 = bl_r2_c1.number_input(
            "Último Custo (R$)",
            min_value=0.0,
            step=0.5,
            value=0.0,
            disabled=not alt_cus1,
        )

        val_default_cus2 = lote_cus1 if (sincronizar_custos and alt_cus1) else 0.0
        lote_cus2 = bl_r2_c2.number_input(
            "Último Valor Pago (R$)",
            min_value=0.0,
            step=0.5,
            value=val_default_cus2 if (sincronizar_custos and alt_cus1) else 0.0,
            disabled=not alt_cus2 or sincronizar_custos,
        )
        if sincronizar_custos and alt_cus1:
            lote_cus2 = lote_cus1

        lote_cus3 = bl_r2_c3.number_input(
            "Últ. Custo s/ Conv. (R$)",
            min_value=0.0,
            step=0.5,
            value=0.0,
            disabled=not alt_cus3,
        )

        val_default_cus4 = lote_cus3 if (sincronizar_custos_sconv and alt_cus3) else 0.0
        lote_cus4 = bl_r2_c4.number_input(
            "Últ. Valor Pago s/ Conv. (R$)",
            min_value=0.0,
            step=0.5,
            value=val_default_cus4 if (sincronizar_custos_sconv and alt_cus3) else 0.0,
            disabled=not alt_cus4 or sincronizar_custos_sconv,
        )
        if sincronizar_custos_sconv and alt_cus3:
            lote_cus4 = lote_cus3

        btn_aplicar_lote = st.button(
            "🚀 Aplicar Alterações ao Lote",
            type="secondary",
            use_container_width=True,
        )

        if btn_aplicar_lote:
            df = st.session_state["df_editado"]
            selecionados = df["Selecionar"] == True
            qtd_sel = selecionados.sum()

            if qtd_sel == 0:
                st.warning("Nenhum produto está marcado com 'Sel.' na grid.")
            else:
                alterou_algo = False

                if alt_bloq and desbloquear_lote:
                    df.loc[selecionados, "co13Bloq"] = "N"
                    alterou_algo = True

                if alt_max and lote_pmax > 0:
                    df.loc[selecionados, "co13PCoMax"] = lote_pmax
                    alterou_algo = True

                if alt_min or sincronizar_precos:
                    valor_min_aplicar = lote_pmax if sincronizar_precos else lote_pmin
                    if valor_min_aplicar > 0:
                        df.loc[selecionados, "co13PCoMin"] = valor_min_aplicar
                        alterou_algo = True

                if alt_cus1 and lote_cus1 > 0:
                    df.loc[selecionados, "co13UlCus1"] = lote_cus1
                    alterou_algo = True

                if alt_cus2 or sincronizar_custos:
                    valor_cus2_aplicar = lote_cus1 if sincronizar_custos else lote_cus2
                    if valor_cus2_aplicar > 0:
                        df.loc[selecionados, "co13UlCus2"] = valor_cus2_aplicar
                        alterou_algo = True

                if alt_cus3 and lote_cus3 > 0:
                    df.loc[selecionados, "co13UlCus3"] = lote_cus3
                    alterou_algo = True

                if alt_cus4 or sincronizar_custos_sconv:
                    valor_cus4_aplicar = (
                        lote_cus3 if sincronizar_custos_sconv else lote_cus4
                    )
                    if valor_cus4_aplicar > 0:
                        df.loc[selecionados, "co13UlCus4"] = valor_cus4_aplicar
                        alterou_algo = True

                if alterou_algo:
                    st.session_state["df_editado"] = df
                    st.success(
                        f"✓ Alterações em lote aplicadas com sucesso para {qtd_sel} produto(s)!"
                    )
                else:
                    st.info(
                        "Nenhum valor maior que zero ou campo selecionado para aplicar."
                    )

    colunas_config = {
        "Selecionar": st.column_config.CheckboxColumn("Sel.", default=True),
        "co13CodPro": st.column_config.TextColumn("Código Produto", disabled=True),
        "co13descri": st.column_config.TextColumn("Descrição", disabled=True),
        "co13Bloq": st.column_config.SelectboxColumn(
            "Bloqueado",
            options=["N", "S"] if alt_bloq else ["S"],
            disabled=not alt_bloq,
        ),
        "co13PCoMax": st.column_config.NumberColumn(
            "Preço Máximo", disabled=not alt_max, format="R$ %.2f"
        ),
        "co13PCoMin": st.column_config.NumberColumn(
            "Preço Mínimo", disabled=not alt_min, format="R$ %.2f"
        ),
        "co13UlCus1": st.column_config.NumberColumn(
            "Último Custo", disabled=not alt_cus1, format="R$ %.2f"
        ),
        "co13UlCus2": st.column_config.NumberColumn(
            "Último Valor Pago", disabled=not alt_cus2, format="R$ %.2f"
        ),
        "co13UlCus3": st.column_config.NumberColumn(
            "Último Custo s/ Conversão", disabled=not alt_cus3, format="R$ %.2f"
        ),
        "co13UlCus4": st.column_config.NumberColumn(
            "Último Valor Pago s/ Conversão", disabled=not alt_cus4, format="R$ %.2f"
        ),
    }

    df_modificado = st.data_editor(
        st.session_state["df_editado"],
        column_config=colunas_config,
        hide_index=True,
        use_container_width=True,
        key="editor_grid",
    )

    # Sincronização em tempo real na grid
    if sincronizar_precos:
        df_modificado["co13PCoMin"] = df_modificado["co13PCoMax"]
    if sincronizar_custos:
        df_modificado["co13UlCus2"] = df_modificado["co13UlCus1"]
    if sincronizar_custos_sconv:
        df_modificado["co13UlCus4"] = df_modificado["co13UlCus3"]

    st.session_state["df_editado"] = df_modificado

    st.divider()
    st.subheader("3. Validação e Gravação")

    col_btn_val, col_btn_exec = st.columns(2)

    with col_btn_val:
        if st.button("🔍 Gerar Query UPDATE (Validação)", use_container_width=True):
            df_orig = st.session_state["df_original"]
            df_fim = st.session_state["df_editado"]
            updates_sql, _, _, total_alterados = montar_alteracoes(
                df_orig,
                df_fim,
                alt_bloq,
                alt_max,
                alt_min,
                alt_cus1,
                alt_cus2,
                alt_cus3,
                alt_cus4,
                sincronizar_precos,
                sincronizar_custos,
                sincronizar_custos_sconv,
            )

            if total_alterados > 0:
                script_sql_validacao = (
                    "BEGIN TRANSACTION;\n\n" + "\n".join(updates_sql) + "\n\nCOMMIT;"
                )
                st.session_state["script_sql_previo"] = script_sql_validacao
                st.info(
                    f"Foram detectadas alterações em {total_alterados} registro(s)."
                )
            else:
                st.session_state["script_sql_previo"] = None
                st.warning("Nenhuma alteração foi detectada nos campos selecionados.")

    if st.session_state.get("script_sql_previo"):
        with st.expander("📄 Código SQL gerado para validação", expanded=True):
            st.code(st.session_state["script_sql_previo"], language="sql")
            st.download_button(
                label="⬇️ Baixar UPDATE (.sql)",
                data=st.session_state["script_sql_previo"],
                file_name=f"validacao_update_{datetime.now().strftime('%Y%m%d%H%M')}.sql",
                mime="text/plain",
                key="down_btn_validacao",
            )

    with col_btn_exec:
        if st.button(
            "💾 Confirmar e Gravar no Banco de Dados",
            type="primary",
            use_container_width=True,
        ):
            df_orig = st.session_state["df_original"]
            df_fim = st.session_state["df_editado"]

            updates_sql, linhas_log_itens, resumo_mudancas, total_alterados = (
                montar_alteracoes(
                    df_orig,
                    df_fim,
                    alt_bloq,
                    alt_max,
                    alt_min,
                    alt_cus1,
                    alt_cus2,
                    alt_cus3,
                    alt_cus4,
                    sincronizar_precos,
                    sincronizar_custos,
                    sincronizar_custos_sconv,
                )
            )

            if total_alterados > 0:
                confirmar_gravacao_dialog(
                    updates_sql, linhas_log_itens, resumo_mudancas, total_alterados
                )
            else:
                st.warning(
                    "Nenhuma alteração foi detectada para os campos selecionados."
                )
