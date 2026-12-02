import streamlit as st
import pandas as pd
import database

database.init_db()

st.subheader("📑 Assinaturas e Contratos")
st.write("Fornecedores recorrentes validados automaticamente nas próximas faturas.")

# Formulário opcional para cadastro manual direto na tela
with st.expander("➕ Cadastrar Nova Assinatura ou Contrato Manualmente"):
    with st.form("form_nova_recorrencia", clear_on_submit=True):
        c1, c2, c3, c4 = st.columns([1.2, 2.5, 1.3, 1.5])
        with c1:
            tipo_in = st.selectbox("Tipo", ["Assinatura", "Contrato"])
        with c2:
            forn_in = st.text_input(
                "Nome do Fornecedor (igual ou parte do nome na fatura)"
            )
        with c3:
            val_in = st.number_input(
                "Valor Esperado (R$)", min_value=0.01, step=0.01, format="%.2f"
            )
        with c4:
            comp_in = st.text_input("Comprador", value="Empresa")
        obs_in = st.text_input("Observação (opcional)")

        if st.form_submit_button("Salvar Recorrência"):
            if forn_in.strip():
                database.salvar_recorrencia(
                    tipo=tipo_in,
                    fornecedor=forn_in.strip(),
                    valor=float(val_in),
                    comprador=comp_in.strip() or "Empresa",
                    obs=obs_in.strip(),
                )
                st.success(f"{tipo_in} de '{forn_in}' salva com sucesso!")
                st.rerun()
            else:
                st.error("Informe o nome do fornecedor.")

st.divider()

recorrencias = database.listar_recorrencias()

if not recorrencias:
    st.info(
        "Nenhuma assinatura ou contrato cadastrado ainda. Use o botão '💾 Salvar Assinatura' na tela Conciliar Fatura ou cadastre acima."
    )
else:
    df_rec = pd.DataFrame(
        recorrencias,
        columns=[
            "ID",
            "Tipo",
            "Fornecedor",
            "Valor Esperado (R$)",
            "Comprador",
            "Observação",
        ],
    )
    df_rec["Valor Esperado (R$)"] = df_rec["Valor Esperado (R$)"].apply(
        lambda v: f"R$ {float(v):,.2f}"
    )
    st.dataframe(df_rec.set_index("ID"), width="stretch")

    st.markdown("#### Remover Assinatura / Contrato")
    col_del, col_btn = st.columns([2, 1])
    with col_del:
        opcoes_del = {
            f"ID {r[0]} - {r[1]}: {r[2]} (R$ {float(r[3]):,.2f})": r[0]
            for r in recorrencias
        }
        selecionado = st.selectbox(
            "Selecione o registro para excluir:", list(opcoes_del.keys())
        )
    with col_btn:
        st.write("")
        st.write("")
        if st.button("🗑 Excluir Selecionado"):
            database.excluir_recorrencia(opcoes_del[selecionado])
            st.success("Registro removido com sucesso!")
            st.rerun()
