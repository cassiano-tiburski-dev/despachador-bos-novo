import re
import unicodedata
from hashlib import sha256
from html import escape

import pandas as pd
import streamlit as st
from st_aggrid import AgGrid, JsCode

REGISTRO = {
    "tipificacao_bo": ("⚖️", "Tipificação original do BO"),
    "local_bo": ("📍", "Local do BO"),
    "data_hora": ("🗓️", "Data do registro"),
    "unidade": ("🏛️", "Unidade policial"),
    "municipio": ("🏙️", "Município do registro"),
    "registro_relacionado": ("🔗", "BOs relacionados"),
    "procedimento_policial_relacionado": ("📁", "Procedimentos relacionados"),
}
ANALISE = {
    "capitulacao_juridica_inicial": ("⚖️", "Tipificação da IA"),
    "local_exato_fato": ("🎯", "Local exato do fato (IA)"),
    "data_hora_fato": ("🕒", "Data e hora do fato"),
    "desejo_representar": ("✍️", "Interesse em representar ou apurar"),
    "suspeitos": ("🔎", "Suspeitos / autoria indicada"),
    "violencia_domestica": ("🏠", "Violência doméstica"),
    "houve_requerimento_mpu": ("🛡️", "Pedido de medida protetiva"),
    "envolve_vulneravel": ("🤝", "Pessoa vulnerável"),
    "vitimas": ("👤", "Vítimas"),
    "testemunhas": ("👁️", "Testemunhas"),
    "outros_envolvidos": ("👥", "Outros envolvidos"),
    "municipio_fato": ("🏙️", "Município do fato"),
    "possivel_motivacao": ("💬", "Motivação"),
    "meio_execucao": ("⚙️", "Meio de execução"),
    "possiveis_indicios_provas": ("📎", "Indícios e provas"),
    "objetos_relacionados": ("📦", "Objetos relacionados"),
}
CONFIANCA = {
    "confianca_autoria_suspeito": ("🔎", "Autoria / suspeitos"),
    "confianca_capitulacao_juridica_inicial": ("⚖️", "Capitulação"),
    "confianca_local_exato": ("📍", "Local"),
    "confianca_janela_temporal": ("🕒", "Janela temporal"),
    "confianca_meio_execucao": ("⚙️", "Meio de execução"),
    "confianca_indicios_provas": ("📎", "Indícios e provas"),
    "confianca_objetos_relacionados": ("📦", "Objetos"),
}
SEMPRE_EXIBIR = frozenset(("tipificacao_bo", "local_bo", "capitulacao_juridica_inicial", "local_exato_fato"))
CRITERIOS = {
    "score_gravidade": "Gravidade",
    "score_viabilidade": "Viabilidade",
    "score_urgencia": "Urgência",
    "score_risco_reiteracao": "Risco de reiteração",
    "score_vulnerabilidade": "Vulnerabilidade",
    "score_repercussao": "Repercussão",
}

ESTILO = """
<style>
[data-testid="stMainBlockContainer"] { padding-top: 3.25rem; }
[class*="st-key-cartao_minuta_"] [data-testid="stCheckbox"] label p { font-weight: 700; }
[class*="st-key-cartao_minuta_"][class*="_sugerida"] { --acento-minuta: #4381db; }
[class*="st-key-cartao_minuta_"][class*="_inadequada"] { --acento-minuta: #d34a54; }
[class*="st-key-cartao_minuta_"]:is([class*="_sugerida"], [class*="_inadequada"]) {
    border-inline-start: 4px solid var(--acento-minuta);
    background: color-mix(in srgb, var(--acento-minuta) 8%, transparent);
    border-radius: 8px;
}
.bo-campos {
    --acento: #467cd1;
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(182px, 100%), 1fr));
    gap: 8px 14px;
    border-inline-start: 4px solid var(--acento);
    background: color-mix(in srgb, var(--acento) 9%, transparent);
    border-radius: 8px;
    padding: 10px 12px;
    margin: 0 0 4px;
}
.bo-analise { --acento: #369b83; }
.bo-campos > div { min-width: 0; }
.bo-campos dt { font-size: .78rem; font-weight: 650; }
.bo-icone { display: inline-block; min-width: 1.55em; }
.bo-campos dd {
    font-size: .92rem; line-height: 1.38; margin: 2px 0 0;
    white-space: pre-wrap; overflow-wrap: anywhere;
}
.bo-destaque { background: #fde9eb; border-radius: 5px; padding: 6px 8px; }
.bo-destaque dt, .bo-destaque dd { color: #9a2632; font-weight: 700; }
.bo-valor-longo summary { cursor: pointer; }
.bo-valor-longo[open] .bo-trecho { display: none; }
.bo-todo { display: none; }
.bo-valor-longo[open] .bo-todo { display: inline; }
@media (prefers-color-scheme: dark) {
    .bo-destaque { background: #4d2028; }
    .bo-destaque dt, .bo-destaque dd { color: #ffb0b8; }
}
</style>
"""


def normalizar(valor):
    return "".join(c for c in unicodedata.normalize("NFD", str(valor or "").casefold())
                   if not unicodedata.combining(c)).strip()


def valor_informado(valor):
    return normalizar(valor).rstrip(".") not in ("", "nao informado", "nao informada", "—")


def campos_importantes(bo):
    destaques = {campo for campo in ("violencia_domestica", "houve_requerimento_mpu", "envolve_vulneravel")
                 if re.match(r"^sim\b", normalizar(bo[campo]))}
    interesse = normalizar(bo["desejo_representar"])
    if re.search(r"\b(nao|sem|ainda|incert\w*|ambigu\w*|desinteresse|indefinid\w*)\b", interesse) is None and re.search(
            r"^sim\b|\b(?:quer|deseja|pretende)\s+(?:representar|(?:que\s+)?(?:os\s+)?fatos\s+sejam\s+apurados)"
            r"|\b(?:manifestou|manifesta|expressou|expressa|tem|ha)\s+interesse\b|\b(?:representacao\s+(?:formalizad\w*|oferecid\w*)"
            r"|representou|ofereceu representacao)\b", interesse):
        destaques.add("desejo_representar")
    suspeito = normalizar(bo["suspeitos"])
    if suspeito and not re.search(
            r"\b(nao|sem|nenhum\w*|ausencia|desconhecid\w*|indefinid\w*|incert\w*|generico|ignorado)\b", suspeito):
        if (normalizar(bo["confianca_autoria_suspeito"]) == "alta"
                or re.search(r"\b(?:autoria|suspeito)\s+(?:definid\w*|identificad\w*)\b", suspeito)):
            destaques.add("suspeitos")
    return destaques


def sem_repeticoes(bo):
    dados = dict(bo)
    for campo, original, aviso in [
        ("capitulacao_juridica_inicial", "tipificacao_bo", "Mesma do BO"),
        ("local_exato_fato", "local_bo", "Mesmo local do BO"),
        ("municipio_fato", "municipio", "Mesmo do registro"),
        ("objetos_relacionados", "possiveis_indicios_provas", ""),
    ]:
        valor = " ".join(normalizar(dados[campo]).split()).rstrip(".")
        if valor_informado(valor) and valor == " ".join(normalizar(dados[original]).split()).rstrip("."):
            dados[campo] = aviso
    return dados


def exibir_campos(bo, rotulos, estilo, destaques=()):
    campos = []
    for campo, (icone, rotulo) in rotulos.items():
        valor = " ".join(str(bo[campo] or "").split())
        ausente = not valor_informado(valor)
        if ausente and campo not in SEMPRE_EXIBIR:
            continue
        classe = ' class="bo-destaque"' if campo in destaques else ""
        conteudo = escape(valor if not ausente else "—")
        if len(valor) > 140:
            inicio = escape(valor[:141].rsplit(" ", 1)[0])
            conteudo = (f'<details class="bo-valor-longo"><summary><span class="bo-trecho">{inicio}…</span>'
                        f'<span class="bo-todo">Recolher</span></summary>{conteudo}</details>')
        campos.append(f'<div{classe}><dt><span class="bo-icone" aria-hidden="true">{icone}</span>{rotulo}</dt>'
                      f"<dd>{conteudo}</dd></div>")
    if campos:
        st.html(f'<dl class="bo-campos {estilo}">{"".join(campos)}</dl>')


def selecionar_bo(bos, unidade):
    ids = [bo["id"] for bo in bos]
    chave_selecao = f"bo_selecionado_{unidade}"
    anterior = st.session_state.get(chave_selecao)
    inicial = anterior if anterior in ids else ids[0]
    # Recria a grade quando o conjunto ou a ordem muda. O widget pode manter a ordem antiga nas atualizações.
    ordem = sha256(",".join(map(str, ids)).encode()).hexdigest()
    dados = pd.DataFrame({
        "id": ids,
        "numero": [bo["numero_bo"] for bo in bos],
        "prioridade": [bo["classe_prioridade"] or "—" for bo in bos],
        "status": [bo["status_envio_sisp"] or "PENDENTE" for bo in bos],
    })
    selecionar_inicial = JsCode("""
        function(event) {
            if (event.api.getSelectedNodes().length === 0) {
                const node = event.api.getDisplayedRowAtIndex(event.context.linhaInicial);
                if (node) node.setSelected(true);
            }
        }
    """)
    resposta = AgGrid(
        dados,
        gridOptions={
            "columnDefs": [
                {"field": "numero", "headerName": "Número do BO", "minWidth": 164, "flex": 2,
                 "tooltipField": "numero", "wrapText": True, "cellStyle": {"lineHeight": "1.35",
                    "display": "flex", "alignItems": "center", "overflowWrap": "anywhere"}},
                {"field": "prioridade", "headerName": "Prioridade", "minWidth": 82, "flex": 1},
                {"field": "status", "headerName": "Envio", "minWidth": 88, "flex": 1, "tooltipField": "status"},
            ],
            "defaultColDef": {"sortable": False, "suppressHeaderMenuButton": True},
            "rowHeight": 46,
            "rowSelection": {"mode": "singleRow", "checkboxes": False, "enableClickSelection": True},
            "context": {"linhaInicial": ids.index(inicial)},
            "onFirstDataRendered": selecionar_inicial,
            "onRowDataUpdated": selecionar_inicial,
            "onCellFocused": JsCode("""
                function(event) {
                    if (event.rowIndex == null || event.rowIndex < 0) return;
                    const node = event.api.getDisplayedRowAtIndex(event.rowIndex);
                    if (node && !node.isSelected()) node.setSelected(true);
                }
            """),
        },
        height=555, key=f"tabela_bos_{unidade}_{ordem}", update_on=["selectionChanged"],
        server_sync_strategy="server_wins",
        enable_enterprise_modules=False, allow_unsafe_jscode=True,
        data_return_mode="CUSTOM",
        custom_jscode_for_grid_return=JsCode("""
            function(params) {
                const [linha] = params.eventData.api.getSelectedRows();
                return {selecionado: linha ? linha.id : null};
            }
        """),
    )
    escolhido = resposta.get("selecionado")
    st.session_state[chave_selecao] = escolhido if escolhido in ids else inicial
    return st.session_state[chave_selecao]
