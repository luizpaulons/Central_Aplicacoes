import streamlit as st
import os
import re
import io
import pandas as pd
from datetime import datetime
import imap_reader
import fatura_parser
import database

st.subheader("📑 Conciliar Fatura")

st.markdown(
    """
    <style>
        hr {
            margin-top: 0.45rem !important;
            margin-bottom: 0.45rem !important;
            border: 0 !important;
            border-top: 1px solid rgba(128, 128, 128, 0.22) !important;
        }
    </style>
""",
    unsafe_allow_html=True,
)

config_env = imap_reader.obter_configuracoes_env()

# Garante definição da pasta 'faturas' mesmo se imap_reader ainda não tiver FATURAS_DIR
FATURAS_DIR = getattr(
    imap_reader,
    "FATURAS_DIR",
    os.path.join(os.path.dirname(os.path.abspath(imap_reader.__file__)), "faturas"),
)
os.makedirs(FATURAS_DIR, exist_ok=True)


def obter_nome_arquivo_vencimento(vencimento_str):
    """Converte vencimento DD/MM/AAAA para AAAAMMDD.xlsx (ex: 05/11/2026 -> 20261105.xlsx)."""
    if hasattr(imap_reader, "formatar_vencimento_aaaammdd"):
        prefixo = imap_reader.formatar_vencimento_aaaammdd(vencimento_str)
        if prefixo:
            return f"{prefixo}.xlsx"

    partes = str(vencimento_str or "").strip().split("/")
    if len(partes) == 3:
        dia, mes, ano = partes[0].zfill(2), partes[1].zfill(2), partes[2].strip()
        if len(ano) == 2:
            ano = f"20{ano}"
        return f"{ano}{mes}{dia}.xlsx"
    return "fatura_importada.xlsx"


if "lancamentos" not in st.session_state:
    st.session_state["lancamentos"] = []
if "emails_processados" not in st.session_state:
    st.session_state["emails_processados"] = []
if "fatura_atual" not in st.session_state:
    st.session_state["fatura_atual"] = None
if "fatura_bytes" not in st.session_state:
    st.session_state["fatura_bytes"] = None
if "vencimento_atual" not in st.session_state:
    st.session_state["vencimento_atual"] = ""
if "valor_total_atual" not in st.session_state:
    st.session_state["valor_total_atual"] = 0.0
if "data_fechamento_atual" not in st.session_state:
    st.session_state["data_fechamento_atual"] = None
if "versao_ui" not in st.session_state:
    st.session_state["versao_ui"] = 0
if "upload_pendente_confirmacao" not in st.session_state:
    st.session_state["upload_pendente_confirmacao"] = None
if "ultimo_upload_assinatura" not in st.session_state:
    st.session_state["ultimo_upload_assinatura"] = None
if "filtro_ativo" not in st.session_state or st.session_state["filtro_ativo"] not in [
    "TODOS",
    "PENDENTES",
    "CONCILIADOS",
    "PARCELADOS",
]:
    st.session_state["filtro_ativo"] = "TODOS"


def forcar_atualizacao_widgets():
    st.session_state["versao_ui"] = st.session_state.get("versao_ui", 0) + 1
    for k in list(st.session_state.keys()):
        if k.startswith("comp_") or k.startswith("manual_") or k.startswith("chk_"):
            del st.session_state[k]


def calcular_proximidade_datas(data_compra_str, data_fatura_str, eh_parcelado=False):
    if not data_compra_str or not data_fatura_str:
        return 50
    try:
        partes_compra = data_compra_str.split("/")
        partes_fatura = data_fatura_str.split("/")
        dia_c, mes_c = int(partes_compra[0]), int(partes_compra[1])
        dia_f, mes_f = int(partes_fatura[0]), int(partes_fatura[1])

        if eh_parcelado:
            return abs(dia_f - dia_c)

        if mes_c == mes_f:
            return abs(dia_f - dia_c)
        elif abs(mes_f - mes_c) == 1:
            return abs((dia_f + 30) - dia_c)
        return 999
    except Exception:
        return 999


def parse_data_ordenacao(data_str):
    if not data_str:
        return datetime.min
    try:
        partes = str(data_str).strip().split("/")
        if len(partes) == 3:
            return datetime.strptime(
                f"{int(partes[0]):02d}/{int(partes[1]):02d}/{partes[2]}", "%d/%m/%Y"
            )
        elif len(partes) == 2:
            return datetime.strptime(
                f"{int(partes[0]):02d}/{int(partes[1]):02d}/2026", "%d/%m/%Y"
            )
        return datetime.min
    except Exception:
        return datetime.min


def detectar_parcelamento(item):
    forn_nome = str(item.get("fornecedor") or item.get("descricao", ""))
    parc_info = item.get("parcela")
    m_parc = re.search(
        r"PARC(?:ELA)?\s*(\d{1,2})\s*/\s*(\d{1,2})", forn_nome, re.IGNORECASE
    )
    m_d = re.search(r"(?:AUTO)?(\d{1,2})D(\d{1,2})", forn_nome, re.IGNORECASE)

    num_parcela = item.get("num_parcela", 1)
    if not parc_info and m_parc:
        num_parcela = int(m_parc.group(1))
        parc_info = f"{int(m_parc.group(1)):02d}/{int(m_parc.group(2)):02d}"
    elif not parc_info and m_d:
        num_parcela = int(m_d.group(1))
        parc_info = f"{int(m_d.group(1)):02d}/{int(m_d.group(2)):02d}"

    eh_parcelado = bool(
        parc_info or "PARC" in forn_nome.upper() or m_d or num_parcela >= 2
    )
    return eh_parcelado, num_parcela, parc_info


def padronizar_anexos_fatura(vencimento_str, lista_lancamentos):
    prefixo = imap_reader.formatar_vencimento_aammdd(vencimento_str)
    if not prefixo:
        return

    for item in lista_lancamentos:
        anexos_atuais = item.get("anexos_nf", [])
        novos_anexos = []
        novos_numeros = []

        for nome_arq in anexos_atuais:
            caminho_orig = os.path.join(imap_reader.NOTAS_DIR, nome_arq)

            m_ja_formatado = re.match(
                r"^\d{6}-(NFSe?)(.+)\.pdf$", nome_arq, re.IGNORECASE
            )
            if m_ja_formatado and not nome_arq.endswith("NFSe4.pdf"):
                num_existente = m_ja_formatado.group(2)
                novos_anexos.append(nome_arq)
                novos_numeros.append(num_existente)
                continue

            num_nf, eh_servico = imap_reader.extrair_numero_e_tipo_nf(
                caminho_orig, nome_arq
            )

            if num_nf and num_nf != "-":
                num_str = str(num_nf).strip()
                if (
                    prefixo
                    and num_str.startswith(prefixo)
                    and len(num_str) > len(prefixo)
                ):
                    num_str = num_str[len(prefixo) :]
                num_final = num_str.lstrip("0") or "0"

                tipo_tag = "NFSe" if eh_servico else "NF"
                novo_nome = f"{prefixo}-{tipo_tag}{num_final}.pdf"
                caminho_novo = os.path.join(imap_reader.NOTAS_DIR, novo_nome)

                if os.path.exists(caminho_orig) and caminho_orig != caminho_novo:
                    try:
                        os.replace(caminho_orig, caminho_novo)
                        novos_anexos.append(novo_nome)
                    except Exception:
                        novos_anexos.append(nome_arq)
                else:
                    novos_anexos.append(
                        novo_nome if os.path.exists(caminho_novo) else nome_arq
                    )
                novos_numeros.append(num_final)
            else:
                novos_anexos.append(nome_arq)
                novos_numeros.append(num_nf)

        item["anexos_nf"] = novos_anexos
        item["numeros_nf"] = novos_numeros


mapa_compradores_raw = database.listar_compradores()
mapa_compradores = {
    k.strip().lower(): v.strip() for k, v in mapa_compradores_raw.items() if k and v
}
recorrencias_ativas = database.listar_recorrencias()


def normalizar_itens_lancamentos(lista_lancs):
    for it in lista_lancs:
        if "fornecedor" not in it or not it["fornecedor"]:
            it["fornecedor"] = it.get("descricao", "")
        comp = str(it.get("comprador") or "").strip()
        if not comp or comp.lower() in ["none", "nan", "null"]:
            it["comprador"] = "Não identificado"
        if "anexos_nf" not in it or it["anexos_nf"] is None:
            it["anexos_nf"] = [it["anexo_nf"]] if it.get("anexo_nf") else []
        if "numeros_nf" not in it or it["numeros_nf"] is None:
            it["numeros_nf"] = []


def consolidar_parcelas_mes_anterior(vencimento_ref, lista_lancs):
    for it in lista_lancs:
        if str(it.get("status", "")).upper().strip() == "CONCILIADO":
            continue

        eh_parc, num_parc, _ = detectar_parcelamento(it)
        if not eh_parc:
            continue

        forn_it = it.get("fornecedor") or it.get("descricao", "")
        val_it = it.get("valor", 0.0)
        dt_it = it.get("data_fatura", "")

        hist = None
        if hasattr(database, "buscar_historico_parcela_anterior"):
            hist = database.buscar_historico_parcela_anterior(
                forn_it, val_it, vencimento_ref, dt_it
            )

        if hist:
            it["status"] = "CONCILIADO"
            tipo_ant = hist.get("tipo") or "Parcela Consolidada"
            it["tipo"] = (
                tipo_ant if "Parcela" in tipo_ant else f"{tipo_ant} (Parcela Anterior)"
            )
            comp_ant = str(hist.get("comprador") or "").strip()
            if comp_ant and comp_ant != "Não identificado":
                it["comprador"] = comp_ant
            if hist.get("email_remetente"):
                it["email_remetente"] = hist["email_remetente"]
            if hist.get("anexos_nf"):
                it["anexos_nf"] = hist["anexos_nf"]
                it["numeros_nf"] = hist.get("numeros_nf") or [
                    imap_reader.extrair_numero_nf_pdf("", a) for a in hist["anexos_nf"]
                ]
            it["observacao"] = (
                f"Consolidado conforme fatura de {hist['vencimento_origem']}"
            )
        elif num_parc >= 2:
            anexos_p1, comp_p1 = database.buscar_nf_parcela_1(forn_it)
            if anexos_p1:
                it["anexos_nf"] = anexos_p1
                it["numeros_nf"] = [
                    imap_reader.extrair_numero_nf_pdf("", a) for a in anexos_p1
                ]
                it["status"] = "CONCILIADO"
                it["tipo"] = "Fiscal (Parcela Recorrente)"
                if comp_p1 and comp_p1 != "Não identificado":
                    it["comprador"] = comp_p1
                it["observacao"] = "NF vinculada da Parcela 01"


def sincronizar_compradores_e_emails(lista_lancs):
    normalizar_itens_lancamentos(lista_lancs)

    for it in lista_lancs:
        rem_salvo = str(it.get("email_remetente") or "").strip().lower()
        if rem_salvo and rem_salvo in mapa_compradores:
            nome_c = mapa_compradores[rem_salvo]
            if it.get("comprador") in [None, "", "Não identificado"]:
                it["comprador"] = nome_c

    if not st.session_state.get("emails_processados"):
        return

    for e in st.session_state["emails_processados"]:
        rem_email = str(e.get("remetente") or "").strip().lower()
        nome_comp = mapa_compradores.get(rem_email)
        anexos_email = e.get("anexos_nf", [])
        v_pago = float(e.get("valor_pago") or 0.0)
        parcelas_e = int(e.get("parcelas") or 1)
        tipo_email = str(e.get("tipo") or "Fiscal").strip().capitalize()
        data_compra_e = str(e.get("data_compra") or "").strip()

        if v_pago <= 0.0 and not anexos_email:
            continue

        for it in lista_lancs:
            anexos_it = it.get("anexos_nf", [])
            match_anexo = (
                any(a in anexos_it for a in anexos_email)
                if (anexos_it and anexos_email)
                else False
            )

            val_it = float(it.get("valor") or 0.0)
            match_valor_cheio = abs(val_it - v_pago) < 0.05
            match_valor_parc = (parcelas_e > 1) and (
                abs(val_it - (v_pago / parcelas_e)) < 0.08
            )

            eh_parc_item, _, _ = detectar_parcelamento(it)
            eh_parc_geral = (parcelas_e > 1) or eh_parc_item

            if match_anexo:
                deu_match = True
            elif match_valor_cheio or match_valor_parc:
                diff = calcular_proximidade_datas(
                    data_compra_e, it.get("data_fatura", ""), eh_parcelado=eh_parc_geral
                )
                deu_match = (diff <= 10) if data_compra_e else True
            else:
                deu_match = False

            if deu_match:
                if nome_comp and it.get("comprador") in [None, "", "Não identificado"]:
                    it["comprador"] = nome_comp
                if not it.get("email_remetente") and rem_email:
                    it["email_remetente"] = rem_email
                if tipo_email == "Gerencial":
                    it["status"] = "CONCILIADO"
                    it["tipo"] = "Aprovação Gerencial"
                    desc_extra = (
                        f" - {e['descricao_compra']}"
                        if e.get("descricao_compra")
                        else ""
                    )
                    it["observacao"] = f"Conciliado via e-mail (Gerencial){desc_extra}"
                elif anexos_email:
                    it["status"] = "CONCILIADO"
                    it["tipo"] = "Fiscal"
                    it["anexos_nf"] = anexos_email
                    it["numeros_nf"] = e.get("numeros_nf", [])


def aplicar_regras_iniciais_nova_fatura(vencimento, lancs):
    ano_fat = (
        vencimento.split("/")[2]
        if "/" in vencimento and len(vencimento.split("/")) == 3
        else "2026"
    )
    for it in lancs:
        dt = str(it.get("data_fatura", ""))
        if len(dt) == 5 and "/" in dt:
            it["data_fatura"] = f"{dt}/{ano_fat}"

    normalizar_itens_lancamentos(lancs)
    consolidar_parcelas_mes_anterior(vencimento, lancs)

    recorrencias_usadas = set()

    for it in lancs:
        if it.get("status") == "CONCILIADO":
            continue
        nome_forn = it.get("fornecedor", it.get("descricao", "")).upper()

        rec_encontrada = None
        for rec in recorrencias_ativas:
            rec_id, rec_tipo, rec_forn, rec_val, rec_comp = (
                rec[0],
                rec[1],
                rec[2].upper(),
                float(rec[3]),
                rec[4],
            )
            if rec_id in recorrencias_usadas:
                continue
            if rec_forn in nome_forn and abs(float(it["valor"]) - rec_val) < 0.05:
                rec_encontrada = rec
                break

        if not rec_encontrada:
            for rec in recorrencias_ativas:
                rec_id, rec_tipo, rec_forn, rec_val, rec_comp = (
                    rec[0],
                    rec[1],
                    rec[2].upper(),
                    float(rec[3]),
                    rec[4],
                )
                if rec_id in recorrencias_usadas:
                    continue
                if rec_forn in nome_forn:
                    rec_encontrada = rec
                    break

        if rec_encontrada:
            rec_id, rec_tipo, rec_forn, rec_val, rec_comp = (
                rec_encontrada[0],
                rec_encontrada[1],
                rec_encontrada[2].upper(),
                float(rec_encontrada[3]),
                rec_encontrada[4],
            )
            recorrencias_usadas.add(rec_id)
            if abs(float(it["valor"]) - rec_val) < 0.05:
                it["status"] = "CONCILIADO"
                it["tipo"] = rec_tipo
                it["recorrente_salvo"] = True
                if rec_comp:
                    it["comprador"] = rec_comp
                it["observacao"] = f"{rec_tipo} validada automaticamente"
            else:
                it["status"] = "PENDENTE"
                it["observacao"] = (
                    f"ALERTA: {rec_tipo} com valor divergente! Esperado: R$ {rec_val:,.2f}"
                )

    padronizar_anexos_fatura(vencimento, lancs)
    sincronizar_compradores_e_emails(lancs)


def salvar_arquivo_fatura_pasta(vencimento_str, file_bytes):
    """Salva o arquivo da fatura na pasta 'faturas' com o nome AAAAMMDD.xlsx."""
    os.makedirs(FATURAS_DIR, exist_ok=True)
    nome_padrao = obter_nome_arquivo_vencimento(vencimento_str)
    caminho_destino = os.path.join(FATURAS_DIR, nome_padrao)
    with open(caminho_destino, "wb") as f:
        f.write(file_bytes)
    return nome_padrao


def executar_importacao_e_recalculo(vencimento, valor_total, lancs, file_bytes):
    """Salva o arquivo renomeado na pasta 'faturas', recalcula os lançamentos e atualiza o banco."""
    nome_arquivo_renomeado = salvar_arquivo_fatura_pasta(vencimento, file_bytes)

    forcar_atualizacao_widgets()
    st.session_state["fatura_atual"] = nome_arquivo_renomeado
    st.session_state["fatura_bytes"] = file_bytes
    st.session_state["vencimento_atual"] = vencimento
    st.session_state["valor_total_atual"] = valor_total
    st.session_state["emails_processados"] = []
    st.session_state["fatura_fechada"] = False
    st.session_state["data_fechamento_atual"] = None

    # Recalcula parcelas anteriores, recorrências, anexos e compradores do zero para o vencimento
    aplicar_regras_iniciais_nova_fatura(vencimento, lancs)
    st.session_state["lancamentos"] = lancs

    # Sobrescreve os dados no banco SQLite para aquele vencimento
    database.salvar_fatura(nome_arquivo_renomeado, vencimento, valor_total, lancs)


def carregar_fatura_do_banco(venc_alvo, nome_arq_fallback=""):
    status_db, dados_salvos = database.carregar_fatura(venc_alvo)
    if not dados_salvos:
        return False

    forcar_atualizacao_widgets()
    faturas_cadastradas = database.listar_faturas()
    info_fat = next((f for f in faturas_cadastradas if f[2] == venc_alvo), None)

    st.session_state["fatura_atual"] = (
        info_fat[1] if info_fat else (nome_arq_fallback or f"Fatura {venc_alvo}")
    )
    st.session_state["vencimento_atual"] = venc_alvo
    st.session_state["valor_total_atual"] = (
        info_fat[3] if info_fat else sum(x.get("valor", 0.0) for x in dados_salvos)
    )
    st.session_state["fatura_fechada"] = status_db == "FECHADA"
    st.session_state["data_fechamento_atual"] = (
        info_fat[5] if (info_fat and len(info_fat) > 5) else None
    )
    st.session_state["emails_processados"] = []

    ano_fat = venc_alvo.split("/")[2] if "/" in venc_alvo else "2026"
    for it in dados_salvos:
        dt = str(it.get("data_fatura", ""))
        if len(dt) == 5 and "/" in dt:
            it["data_fatura"] = f"{dt}/{ano_fat}"

    normalizar_itens_lancamentos(dados_salvos)
    if status_db != "FECHADA":
        consolidar_parcelas_mes_anterior(venc_alvo, dados_salvos)
    padronizar_anexos_fatura(venc_alvo, dados_salvos)
    sincronizar_compradores_e_emails(dados_salvos)
    st.session_state["lancamentos"] = dados_salvos
    return True


if not st.session_state["lancamentos"]:
    faturas_cadastradas = database.listar_faturas()
    if faturas_cadastradas:
        carregar_fatura_do_banco(faturas_cadastradas[0][2], faturas_cadastradas[0][1])

faturas_disponiveis = database.listar_faturas()
opcoes_vencimentos = [f[2] for f in faturas_disponiveis]
mapa_info_faturas = {f[2]: f"{f[2]} — {f[4]} ({f[1]})" for f in faturas_disponiveis}

col1, col2, col3 = st.columns([1.2, 1.1, 1.0])
with col1:
    uploaded_file = st.file_uploader("1. Importar nova fatura (.xlsx)", type=["xlsx"])

with col2:
    st.write("2. Consultar Fatura por Vencimento")
    if opcoes_vencimentos:
        venc_atual_sessao = st.session_state.get("vencimento_atual", "")
        idx_venc = (
            opcoes_vencimentos.index(venc_atual_sessao)
            if venc_atual_sessao in opcoes_vencimentos
            else 0
        )
        venc_escolhido = st.selectbox(
            "Selecione o vencimento:",
            options=opcoes_vencimentos,
            index=idx_venc,
            format_func=lambda v: mapa_info_faturas.get(v, v),
            key="sel_vencimento_consulta",
            label_visibility="collapsed",
        )
        if st.button("📂 Carregar Vencimento", width="stretch"):
            if carregar_fatura_do_banco(venc_escolhido):
                st.rerun()
    else:
        st.caption("Nenhuma fatura salva no banco.")

with col3:
    st.write("3. Leitura dos E-mails Corporativos")
    ler_emails = st.button(
        "📥 Buscar E-mails da Pasta 'Cartao de credito'", width="stretch"
    )

# =============================================================
# PROCESSAMENTO DE UPLOAD COM RENOMEAÇÃO AAAAMMDD E CONFIRMAÇÃO
# =============================================================
if uploaded_file is not None:
    file_bytes = uploaded_file.getvalue()
    assinatura_arquivo = f"{uploaded_file.name}_{len(file_bytes)}_{hash(file_bytes)}"

    if st.session_state["ultimo_upload_assinatura"] != assinatura_arquivo:
        resultado_parser = fatura_parser.processar_fatura_xlsx(io.BytesIO(file_bytes))

        if isinstance(resultado_parser, tuple) and len(resultado_parser) == 4:
            sucesso_parser, resp_venc, valor_total, lancs = resultado_parser
            vencimento = resp_venc if sucesso_parser else None
            msg_erro_parser = resp_venc if not sucesso_parser else ""
        elif isinstance(resultado_parser, tuple) and len(resultado_parser) == 3:
            vencimento, valor_total, lancs = resultado_parser
            sucesso_parser = bool(vencimento and lancs)
            msg_erro_parser = "Arquivo fora do layout da fatura! Verifique se enviou a planilha correta do cartão de crédito."
        else:
            sucesso_parser, vencimento, valor_total, lancs = False, None, 0.0, []
            msg_erro_parser = "Arquivo fora do layout da fatura! Verifique se enviou a planilha correta do cartão de crédito."

        if not sucesso_parser or not vencimento or not lancs:
            st.error(f"❌ {msg_erro_parser}")
        else:
            nome_padrao = obter_nome_arquivo_vencimento(vencimento)
            caminho_fatura_existente = os.path.join(FATURAS_DIR, nome_padrao)
            _, dados_existentes_db = database.carregar_fatura(vencimento)

            if os.path.exists(caminho_fatura_existente) or bool(dados_existentes_db):
                # Já existe fatura importada para este vencimento: solicita confirmação
                st.session_state["upload_pendente_confirmacao"] = {
                    "assinatura": assinatura_arquivo,
                    "vencimento": vencimento,
                    "valor_total": valor_total,
                    "lancs": lancs,
                    "file_bytes": file_bytes,
                    "nome_padrao": nome_padrao,
                }
            else:
                # Primeira importação para este vencimento: salva como AAAAMMDD.xlsx e calcula
                st.session_state["ultimo_upload_assinatura"] = assinatura_arquivo
                st.session_state["upload_pendente_confirmacao"] = None
                executar_importacao_e_recalculo(
                    vencimento, valor_total, lancs, file_bytes
                )
                st.success(
                    f"✅ Fatura importada e salva como `{nome_padrao}` na pasta `faturas`."
                )
                st.rerun()

# Caixa de confirmação caso já exista fatura com o mesmo vencimento
if st.session_state.get("upload_pendente_confirmacao"):
    pend = st.session_state["upload_pendente_confirmacao"]
    st.warning(
        f"⚠️ Já existe uma fatura importada para o vencimento **{pend['vencimento']}** "
        f"(`{pend['nome_padrao']}`). Deseja sobrepor a fatura já importada e recalcular os lançamentos?"
    )
    col_sim, col_nao, _ = st.columns([1.2, 1.2, 2.6])
    with col_sim:
        if st.button("✅ Sim, sobrepor e recalcular", type="primary", width="stretch"):
            st.session_state["ultimo_upload_assinatura"] = pend["assinatura"]
            st.session_state["upload_pendente_confirmacao"] = None
            executar_importacao_e_recalculo(
                pend["vencimento"],
                pend["valor_total"],
                pend["lancs"],
                pend["file_bytes"],
            )
            st.success(
                f"✅ Fatura `{pend['nome_padrao']}` sobrescrita e lançamentos recalculados!"
            )
            st.rerun()
    with col_nao:
        if st.button("❌ Não, manter como está", width="stretch"):
            st.session_state["ultimo_upload_assinatura"] = pend["assinatura"]
            st.session_state["upload_pendente_confirmacao"] = None
            st.info("Importação cancelada. A fatura anterior foi mantida como está.")
            st.rerun()

vencimento = st.session_state["vencimento_atual"]
valor_total = st.session_state["valor_total_atual"]
lancamentos = st.session_state["lancamentos"]
fatura_fechada = st.session_state.get("fatura_fechada", False)
data_fechamento = st.session_state.get("data_fechamento_atual")

if lancamentos:
    normalizar_itens_lancamentos(lancamentos)
    status_cabecalho = "🔒 FECHADA" if fatura_fechada else "📝 ABERTA (Em Conciliação)"

    col_info, col_reset = st.columns([3.5, 1])
    with col_info:
        st.info(
            f"**Fatura:** {st.session_state.get('fatura_atual', '')} | "
            f"**Vencimento:** {vencimento} | "
            f"**Valor Total:** R$ {valor_total:,.2f} | "
            f"**Situação:** {status_cabecalho}"
        )
    with col_reset:
        if not fatura_fechada:
            if st.button(
                "🧹 Limpar Compradores",
                help="Remove compradores salvos incorretamente nos itens pendentes",
                width="stretch",
            ):
                for it in lancamentos:
                    if str(
                        it.get("status", "")
                    ).upper().strip() != "CONCILIADO" and not it.get("email_remetente"):
                        it["comprador"] = "Não identificado"
                forcar_atualizacao_widgets()
                st.rerun()

    if fatura_fechada:
        col_aviso, col_reabrir = st.columns([3.5, 1])
        with col_aviso:
            txt_fech = f" em **{data_fechamento}**" if data_fechamento else ""
            st.warning(
                f"🔒 **Situação da Fatura:** Esta fatura está **FECHADA**{txt_fech} e consolidada. Os lançamentos abaixo estão em modo somente leitura."
            )
        with col_reabrir:
            if st.button("🔓 Reabrir Fatura", width="stretch"):
                database.reabrir_fatura(vencimento)
                st.session_state["fatura_fechada"] = False
                st.session_state["data_fechamento_atual"] = None
                st.rerun()

    if ler_emails and not fatura_fechada:
        host = config_env["host"]
        porta = config_env["port"]
        user = config_env["user"]
        pwd = config_env["password"]
        pasta = config_env["folder"]

        with st.spinner(f"Buscando e-mails com vencimento {vencimento}..."):
            sucesso, res = imap_reader.buscar_emails_imap(
                host, porta, user, pwd, pasta, data_vencimento_fatura=vencimento
            )
            if not sucesso:
                st.error(f"Erro: {res}")
            else:
                st.session_state["emails_processados"] = res
                for e in st.session_state["emails_processados"]:
                    e["vinculado"] = False
                    e["motivo_falha"] = ""

                itens_usados = set()

                for email_compra in st.session_state["emails_processados"]:
                    valor_pago = float(email_compra.get("valor_pago") or 0.0)
                    email_rem = str(email_compra.get("remetente") or "").lower().strip()
                    nome_comp = mapa_compradores.get(email_rem, "Não identificado")
                    data_compra_email = str(
                        email_compra.get("data_compra") or ""
                    ).strip()
                    anexos_email = email_compra.get("anexos_nf", [])
                    numeros_nf_email = email_compra.get("numeros_nf", [])
                    tipo_email = (
                        str(email_compra.get("tipo") or "Fiscal").strip().capitalize()
                    )
                    parcelas_email = int(email_compra.get("parcelas") or 1)
                    desc_compra = str(
                        email_compra.get("descricao_compra") or ""
                    ).strip()

                    vinculo_anterior = False
                    if anexos_email:
                        for idx_it, it in enumerate(lancamentos):
                            if idx_it in itens_usados:
                                continue
                            anexos_it = it.get("anexos_nf", [])
                            if any(a in anexos_it for a in anexos_email):
                                email_compra["vinculado"] = True
                                it["status"] = "CONCILIADO"
                                it["tipo"] = "Fiscal"
                                it["email_remetente"] = email_rem
                                if nome_comp != "Não identificado":
                                    it["comprador"] = nome_comp
                                it["numeros_nf"] = numeros_nf_email
                                itens_usados.add(idx_it)
                                vinculo_anterior = True
                                break
                    if vinculo_anterior:
                        continue

                    candidatos = []
                    for idx_it, it in enumerate(lancamentos):
                        if idx_it in itens_usados:
                            continue

                        valor_item = float(it.get("valor") or 0.0)
                        match_valor = False

                        if abs(valor_item - valor_pago) < 0.05:
                            match_valor = True
                        elif parcelas_email > 1:
                            val_div = valor_pago / parcelas_email
                            if abs(valor_item - val_div) < 0.08:
                                match_valor = True

                        if match_valor:
                            eh_parc_item, _, _ = detectar_parcelamento(it)
                            eh_parc_geral = (parcelas_email > 1) or eh_parc_item
                            diff_dias = calcular_proximidade_datas(
                                data_compra_email,
                                it.get("data_fatura", ""),
                                eh_parcelado=eh_parc_geral,
                            )
                            forn_it = (
                                it.get("fornecedor") or it.get("descricao", "")
                            ).upper()
                            prio_parc = (
                                0
                                if (
                                    parcelas_email > 1
                                    and (
                                        "PARC" in forn_it
                                        or re.search(r"\d{1,2}D\d{1,2}", forn_it)
                                    )
                                )
                                else 10
                            )
                            candidatos.append((prio_parc, diff_dias, idx_it, it))

                    if candidatos:
                        candidatos.sort(key=lambda x: (x[0], x[1]))
                        _, _, idx_esc, melhor_item = candidatos[0]
                        melhor_item["status"] = "CONCILIADO"
                        melhor_item["tipo"] = (
                            "Aprovação Gerencial"
                            if tipo_email == "Gerencial"
                            else tipo_email
                        )
                        melhor_item["email_remetente"] = email_rem

                        if nome_comp != "Não identificado":
                            melhor_item["comprador"] = nome_comp

                        if anexos_email:
                            melhor_item["anexos_nf"] = anexos_email
                            melhor_item["numeros_nf"] = numeros_nf_email

                        obs_p = (
                            f" (Parcela {melhor_item.get('parcela')})"
                            if melhor_item.get("parcela")
                            else ""
                        )
                        desc_extra = f" - {desc_compra}" if desc_compra else ""
                        melhor_item["observacao"] = (
                            f"Conciliado via e-mail ({tipo_email}) de {data_compra_email}{obs_p}{desc_extra}"
                        )

                        email_compra["vinculado"] = True
                        itens_usados.add(idx_esc)
                    else:
                        if parcelas_email > 1:
                            val_calc = valor_pago / parcelas_email
                            email_compra["motivo_falha"] = (
                                f"Parcela (~R$ {val_calc:,.2f}) não encontrada na fatura"
                            )
                        else:
                            email_compra["motivo_falha"] = (
                                f"Valor (R$ {valor_pago:,.2f}) não encontrado na fatura"
                            )

                padronizar_anexos_fatura(vencimento, lancamentos)
                database.salvar_fatura(
                    st.session_state["fatura_atual"] or "Fatura",
                    vencimento,
                    valor_total,
                    lancamentos,
                )
                forcar_atualizacao_widgets()
                st.rerun()

    # Detalhes dos E-mails Lidos
    if st.session_state["emails_processados"]:
        tot_e = len(st.session_state["emails_processados"])
        vinc_e = sum(
            1 for e in st.session_state["emails_processados"] if e["vinculado"]
        )
        with st.expander(
            f"📬 Detalhes dos E-mails Lidos ({vinc_e} vinculados / {tot_e - vinc_e} não vinculados)"
        ):
            dados_tabela_email = []
            for idx_e, e in enumerate(st.session_state["emails_processados"], start=1):
                motivo = (
                    "Vinculado com Sucesso ✔"
                    if e["vinculado"]
                    else (e.get("motivo_falha") or "Pendente de correspondência")
                )
                dados_tabela_email.append(
                    {
                        "Nº": idx_e,
                        "E-mail": e["remetente"],
                        "Comprador": mapa_compradores.get(
                            e["remetente"], "Não cadastrado"
                        ),
                        "Tipo": e.get("tipo", "Fiscal"),
                        "Data": e["data_compra"] or "-",
                        "Vencimento": e.get("vencimento") or vencimento,
                        "Parcelas": f"{e.get('parcelas', 1)}x",
                        "Valor": f"R$ {e['valor_pago']:,.2f}",
                        "NF": ", ".join(e.get("numeros_nf", [])) or "-",
                        "Vinculado?": "SIM ✔" if e["vinculado"] else "NÃO ❌",
                        "Motivo / Diagnóstico": motivo,
                    }
                )
            df_em = pd.DataFrame(dados_tabela_email).set_index("Nº")
            st.dataframe(df_em, width="stretch")

    # Controles de Filtros e Ordenação (com chave dinâmica para preservar o filtro ativo)
    st.markdown("### Lançamentos da Fatura")
    total_itens = len(lancamentos)
    conciliados_count = sum(
        1
        for x in lancamentos
        if str(x.get("status", "")).upper().strip() == "CONCILIADO"
    )
    pendentes_count = total_itens - conciliados_count
    parcelados_count = sum(1 for x in lancamentos if detectar_parcelamento(x)[0])

    opcoes_filtro = ["TODOS", "PENDENTES", "CONCILIADOS", "PARCELADOS"]
    filtro_atual_seguro = st.session_state.get("filtro_ativo", "TODOS")
    if filtro_atual_seguro not in opcoes_filtro:
        filtro_atual_seguro = "TODOS"
        st.session_state["filtro_ativo"] = "TODOS"

    chave_radio = f"radio_filtro_{total_itens}_{pendentes_count}_{conciliados_count}"

    def ao_mudar_filtro():
        st.session_state["filtro_ativo"] = st.session_state[chave_radio]

    col_f, col_ord = st.columns([1.8, 1])
    with col_f:
        filtro_sel = st.radio(
            "Filtrar lançamentos:",
            options=opcoes_filtro,
            index=opcoes_filtro.index(filtro_atual_seguro),
            format_func=lambda x: (
                f"Todos ({total_itens})"
                if x == "TODOS"
                else (
                    f"⏳ Pendentes ({pendentes_count})"
                    if x == "PENDENTES"
                    else (
                        f"✔ Conciliados ({conciliados_count})"
                        if x == "CONCILIADOS"
                        else f"💳 Parcelados ({parcelados_count})"
                    )
                )
            ),
            key=chave_radio,
            on_change=ao_mudar_filtro,
            horizontal=True,
        )
    with col_ord:
        ordem_sel = st.selectbox(
            "Ordenar por:",
            [
                "Ordem da Fatura",
                "Data (Crescente)",
                "Data (Decrescente)",
                "Valor (Maior)",
                "Valor (Menor)",
                "Fornecedor",
            ],
            key="ordenacao_ativa",
        )

    indices = list(range(len(lancamentos)))
    if ordem_sel == "Data (Crescente)":
        indices.sort(
            key=lambda i: parse_data_ordenacao(lancamentos[i].get("data_fatura", ""))
        )
    elif ordem_sel == "Data (Decrescente)":
        indices.sort(
            key=lambda i: parse_data_ordenacao(lancamentos[i].get("data_fatura", "")),
            reverse=True,
        )
    elif ordem_sel == "Valor (Maior)":
        indices.sort(key=lambda i: lancamentos[i].get("valor", 0.0), reverse=True)
    elif ordem_sel == "Valor (Menor)":
        indices.sort(key=lambda i: lancamentos[i].get("valor", 0.0))
    elif ordem_sel == "Fornecedor":
        indices.sort(
            key=lambda i: (
                lancamentos[i].get("fornecedor") or lancamentos[i].get("descricao", "")
            ).lower()
        )

    h1, h2, h3, h4, h5, h6, h7, h8 = st.columns(
        [1.0, 2.5, 1.2, 1.8, 1.3, 1.1, 1.8, 1.5]
    )
    h1.markdown("**Data**")
    h2.markdown("**Fornecedor**")
    h3.markdown("**Valor**")
    h4.markdown("**Comprador**")
    h5.markdown("**Anexos**")
    h6.markdown("**Nº da NF**")
    h7.markdown("**Conciliação Manual**")
    h8.markdown("**Status**")
    st.divider()

    nomes_cadastrados = sorted(
        list(set(list(mapa_compradores.values()) + ["Terceiros", "Empresa"]))
    )
    lista_opcoes_compradores = ["Não identificado"] + [
        n for n in nomes_cadastrados if n != "Não identificado"
    ]
    v_ui = st.session_state.get("versao_ui", 0)

    def ao_mudar_comprador(idx_alterado, chave_widget):
        novo_comp = st.session_state[chave_widget]
        lancamentos[idx_alterado]["comprador"] = novo_comp
        if lancamentos[idx_alterado].get("tipo") in ["Assinatura", "Contrato"]:
            forn_r = lancamentos[idx_alterado].get("fornecedor") or lancamentos[
                idx_alterado
            ].get("descricao", "")
            val_r = float(lancamentos[idx_alterado].get("valor") or 0.0)
            database.salvar_recorrencia(
                tipo=lancamentos[idx_alterado]["tipo"],
                fornecedor=forn_r,
                valor=val_r,
                comprador=novo_comp,
                obs=f"Salvo da fatura de {vencimento} (item {idx_alterado + 1})",
            )
        database.salvar_fatura(
            st.session_state.get("fatura_atual") or "Fatura",
            vencimento,
            valor_total,
            lancamentos,
        )

    def ao_mudar_acao_manual(idx_alterado, chave_widget):
        nova_acao = st.session_state.get(chave_widget, "Pendente")
        item_alvo = lancamentos[idx_alterado]

        if nova_acao == "Pendente":
            item_alvo["status"] = "PENDENTE"
            item_alvo["tipo"] = ""
            item_alvo["recorrente_salvo"] = False
        elif nova_acao in ["Assinatura", "Contrato"]:
            item_alvo["status"] = "CONCILIADO"
            item_alvo["tipo"] = nova_acao
            item_alvo["recorrente_salvo"] = True
            forn_rec = item_alvo.get("fornecedor") or item_alvo.get("descricao", "")
            comp_rec = item_alvo.get("comprador") or "Empresa"
            val_rec = float(item_alvo.get("valor") or 0.0)

            database.salvar_recorrencia(
                tipo=nova_acao,
                fornecedor=forn_rec,
                valor=val_rec,
                comprador=comp_rec,
                obs=f"Salvo da fatura de {vencimento} (item {idx_alterado + 1})",
            )
            st.toast(f"✔ {nova_acao} de '{forn_rec}' salva em Assinaturas & Contratos!")
        else:
            item_alvo["status"] = "CONCILIADO"
            item_alvo["tipo"] = nova_acao
            item_alvo["recorrente_salvo"] = False

        database.salvar_fatura(
            st.session_state.get("fatura_atual") or "Fatura",
            vencimento,
            valor_total,
            lancamentos,
        )

    for idx in indices:
        item = lancamentos[idx]
        status_item = str(item.get("status", "PENDENTE")).upper().strip()
        forn_nome = item.get("fornecedor") or item.get("descricao", "")
        eh_parcelado, _, parc_info = detectar_parcelamento(item)

        if filtro_sel == "PENDENTES" and status_item != "PENDENTE":
            continue
        if filtro_sel == "CONCILIADOS" and status_item != "CONCILIADO":
            continue
        if filtro_sel == "PARCELADOS" and not eh_parcelado:
            continue

        with st.container():
            c1, c2, c3, c4, c5, c6, c7, c8 = st.columns(
                [1.0, 2.5, 1.2, 1.8, 1.3, 1.1, 1.8, 1.5]
            )

            # 1. Data
            c1.write(f"**{item.get('data_fatura', '')}**")

            # 2. Fornecedor
            c2.write(forn_nome)

            # 3. Valor
            c3.write(f"R$ {item.get('valor', 0.0):,.2f}")

            # 4. Comprador
            with c4:
                comp_atual = str(item.get("comprador") or "Não identificado").strip()
                if not comp_atual or comp_atual.lower() == "none":
                    comp_atual = "Não identificado"
                    item["comprador"] = comp_atual

                if not fatura_fechada:
                    if comp_atual not in lista_opcoes_compradores:
                        lista_opcoes_compradores.append(comp_atual)
                    chave_comp = f"comp_{vencimento}_{v_ui}_{idx}"
                    st.selectbox(
                        "Comprador",
                        options=lista_opcoes_compradores,
                        index=lista_opcoes_compradores.index(comp_atual),
                        key=chave_comp,
                        on_change=ao_mudar_comprador,
                        args=(idx, chave_comp),
                        label_visibility="collapsed",
                    )
                else:
                    st.write(comp_atual)

            # 5. Anexos
            anexos = item.get("anexos_nf", [])
            tipo_atual = str(item.get("tipo") or "").strip()
            with c5:
                if anexos:
                    for id_a, n_arq in enumerate(anexos):
                        caminho_nf = os.path.join(imap_reader.NOTAS_DIR, n_arq)
                        if os.path.exists(caminho_nf):
                            with open(caminho_nf, "rb") as f_pdf:
                                st.download_button(
                                    label=f"📄 {n_arq}",
                                    data=f_pdf.read(),
                                    file_name=n_arq,
                                    mime="application/pdf",
                                    key=f"btn_nf_{vencimento}_{v_ui}_{idx}_{id_a}",
                                )
                elif tipo_atual in ["Gerencial", "Aprovação Gerencial"] and item.get(
                    "email_remetente"
                ):
                    st.caption("Gerencial (E-mail)")
                else:
                    st.write("-")

            # 6. Nº da NF
            with c6:
                nums = [n for n in item.get("numeros_nf", []) if n and n != "-"]
                if nums:
                    for n in nums:
                        st.markdown(f"`{n}`")
                else:
                    st.write("-")

            # 7. Conciliação Manual
            with c7:
                tem_nf = len(anexos) > 0
                veio_de_email_gerencial = (
                    status_item == "CONCILIADO"
                    and tipo_atual in ["Gerencial", "Aprovação Gerencial"]
                    and bool(item.get("email_remetente"))
                )
                consolidado_mes_anterior = (
                    status_item == "CONCILIADO" and "Parcela Anterior" in tipo_atual
                )

                if fatura_fechada:
                    st.caption(f"🔒 {tipo_atual or 'Consolidado'}")
                elif tem_nf or tipo_atual in ["Fiscal", "Fiscal (Parcela Recorrente)"]:
                    st.caption("✔ Automático (NF)")
                elif veio_de_email_gerencial:
                    st.caption("✔ Automático (Gerencial)")
                    if item.get("observacao"):
                        st.caption(item["observacao"])
                elif consolidado_mes_anterior:
                    st.caption(f"✔ {tipo_atual}")
                    if item.get("observacao"):
                        st.caption(item["observacao"])
                else:
                    opcoes_m = [
                        "Pendente",
                        "Assinatura",
                        "Contrato",
                        "Despesa de Terceiro",
                        "Aprovação Gerencial",
                    ]
                    idx_pad = (
                        opcoes_m.index(tipo_atual) if tipo_atual in opcoes_m else 0
                    )
                    chave_manual = f"manual_{vencimento}_{v_ui}_{idx}"

                    acao = st.selectbox(
                        "Ação",
                        opcoes_m,
                        index=idx_pad,
                        key=chave_manual,
                        on_change=ao_mudar_acao_manual,
                        args=(idx, chave_manual),
                        label_visibility="collapsed",
                    )

                    if acao in ["Assinatura", "Contrato"]:
                        st.caption("✔ Salvo em Assinaturas & Contratos")

            # 8. Status + Badge Parcelado abaixo
            with c8:
                if status_item == "CONCILIADO":
                    st.markdown(
                        "<div style='background-color:#e6f4ea; color:#137333; padding:5px 10px; "
                        "border-radius:6px; font-weight:600; font-size:0.88rem; text-align:center;'>"
                        "✔ Conciliado</div>",
                        unsafe_allow_html=True,
                    )
                else:
                    st.markdown(
                        "<div style='background-color:#fef7e0; color:#b06000; padding:5px 10px; "
                        "border-radius:6px; font-weight:600; font-size:0.88rem; text-align:center;'>"
                        "⏳ Pendente</div>",
                        unsafe_allow_html=True,
                    )

                if eh_parcelado:
                    rotulo_parc = (
                        f"Parcelado ({parc_info})" if parc_info else "Parcelado"
                    )
                    st.markdown(
                        f"<div style='margin-top:4px; text-align:center;'>"
                        f"<code style='font-size:0.78rem;'>{rotulo_parc}</code></div>",
                        unsafe_allow_html=True,
                    )

            st.divider()

    # Botões de Salvamento e Fechamento
    if not fatura_fechada:
        pendentes = sum(
            1
            for x in lancamentos
            if str(x.get("status", "")).upper().strip() == "PENDENTE"
        )
        col_s, col_f = st.columns([1, 1])
        with col_s:
            if st.button("💾 Salvar Rascunho"):
                database.salvar_fatura(
                    st.session_state["fatura_atual"] or "Fatura",
                    vencimento,
                    valor_total,
                    lancamentos,
                )
                st.success("Progresso salvo com sucesso!")
        with col_f:
            if pendentes > 0:
                st.button(f"🔒 Fechar Fatura ({pendentes} pendentes)", disabled=True)
            else:
                if st.button("🔒 Fechar Fatura Definitivamente", type="primary"):
                    database.fechar_fatura(vencimento, lancamentos)
                    st.session_state["fatura_fechada"] = True
                    st.success("Fatura fechada e consolidada com sucesso!")
                    st.rerun()
else:
    st.info(
        "Nenhuma fatura carregada. Faça o upload do arquivo .xlsx acima ou selecione um vencimento salvo."
    )
