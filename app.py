import json
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import streamlit as st
from dotenv import load_dotenv

from banco import (NOTAS, PENDENTE, PRONTO_PARA_REMESSA, STATUS_PROTEGIDOS_EXCLUSAO, TIPOS, abrir, analisar,
                   aplicar_alteracoes, atribuir_bos_anteriores, cadastrar_unidade, caminho_banco_unidade, excluir_bos, iniciar,
                   listar_bos_anteriores, listar_unidades, prioridade, proposta_em_trechos, publicar,
                   remover_unidade, salvar_proposta, versao_atual)
from campos_bo import campos_originais
from config_login_local import ler_config_login, salvar_config_login
from google_gmail import testar_google
from motor_codex import BASE, PROPOSTA, consultar, instrucoes_analise, skill
from navegador_sisp import perfil_sisp_disponivel
from outlook_graph import ASSUNTO_TESTE, testar_outlook
from painel_bo import (ANALISE, CONFIANCA, CRITERIOS, ESTILO, REGISTRO, campos_importantes,
                       exibir_campos, selecionar_bo, sem_repeticoes, valor_informado)
from rotulos_sisp import FILAS_REMESSA

load_dotenv(BASE / ".env")
DB = Path(os.getenv("BOS_DB_PATH") or BASE / "bos.db").resolve()
PDFS = Path(os.getenv("BOS_PDF_DIR") or BASE / "pdf_bos").resolve()


def iniciar_sisp(script, *, unidade, banco_unidade, fila_remessa=None):
    if fila_remessa and not perfil_sisp_disponivel():
        st.warning("O Chrome do SISP está em uso por outra rodada. Feche a janela dessa rodada antes de enviar.")
        return
    pasta_pdfs = PDFS / banco_unidade.parent.name
    login = ler_config_login()
    ambiente = {**os.environ, "BOS_DB_PATH": str(banco_unidade), "BOS_PDF_DIR": str(pasta_pdfs),
                "SISP_UNIDADE": unidade, "SISP_USUARIO": login["cpf"],
                "OUTLOOK_CLIENT_ID": login["outlook_client_id"],
                "GOOGLE_CLIENT_ID": login["google_client_id"],
                "GOOGLE_CLIENT_SECRET": login["google_client_secret"]}
    usar_outlook = st.session_state.get("usar_outlook_login", True)
    usar_google = st.session_state.get(
        "usar_google_login",
        bool(login["google_client_id"] and login["google_client_secret"] and not login["outlook_client_id"]),
    )
    ambiente["SISP_LOGIN_OUTLOOK"] = "1" if usar_outlook else "0"
    ambiente["SISP_LOGIN_GOOGLE"] = "1" if usar_google else "0"
    coleta = script.startswith("raspador_")
    if coleta:
        pasta_pdfs.mkdir(parents=True, exist_ok=True)
        ambiente["BOS_PDF_DIR"] = tempfile.mkdtemp(prefix="coleta-", dir=pasta_pdfs)
    if fila_remessa:
        ambiente["SISP_FILA_REMESSA"] = fila_remessa
    subprocess.Popen([sys.executable, str(BASE / script)], cwd=BASE, env=ambiente,
                     creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    if coleta:
        fila = ("Encaminhamentos → Recebidos de outra unidade" if script == "raspador_sisp_outras_un.py"
                else "Registros desta Unidade")
        proxima_etapa = f"O Despachador abrirá {fila} em {unidade}."
    else:
        proxima_etapa = (f"O Despachador abrirá {FILAS_REMESSA[fila_remessa]} em {unidade} "
                         "e iniciará a remessa assim que a fila estiver visível.")
    st.info(f"Se o SISP pedir login, conclua-o no Chrome. {proxima_etapa}")


def processar(limite, banco_unidade):
    with abrir(banco_unidade) as db:
        bos = db.execute(f"SELECT * FROM bos WHERE {PENDENTE} ORDER BY id LIMIT ?", (limite,)).fetchall()
    if not bos:
        st.info("Nenhum BO com texto integral aguardando análise.")
        return
    barra = st.progress(0)
    for indice, bo in enumerate(bos, 1):
        try:
            with abrir(DB) as db:
                versao = versao_atual(db)
            with abrir(banco_unidade) as db:
                analisar(db, bo, consultar, versao=versao)
        except Exception as exc:
            st.error(f"{bo['numero_bo']} · Análise pendente. {exc}")
        barra.progress(indice / len(bos), text=f"{indice} de {len(bos)} boletins")


def mostrar_pdf(link):
    if not link:
        return
    partes = urlsplit(link)
    if partes.scheme in ("https", "http"):
        st.link_button("Abrir PDF original", link)
        return
    caminho = Path(url2pathname(("//" + partes.netloc if partes.netloc else "") + partes.path)
                   if partes.scheme == "file" else link)
    if caminho.suffix.lower() == ".pdf" and caminho.is_file():
        with caminho.open("rb") as arquivo:
            st.download_button("Abrir PDF original", arquivo, file_name=caminho.name, mime="application/pdf")
    else:
        st.caption("PDF original indisponível no caminho registrado.")


def gravar(banco_unidade, bo, campos):
    atribuicoes = ", ".join(f"{campo}=?" for campo in campos)
    with abrir(banco_unidade) as db:
        alterados = db.execute(f"UPDATE bos SET {atribuicoes}, revisao=revisao+1 WHERE id=? AND revisao=?",
                               (*campos.values(), bo["id"], bo["revisao"])).rowcount
        if not alterados:
            raise ValueError("A ficha foi alterada em outra sessão. Atualize antes de salvar.")


def ficha(bo):
    st.subheader(bo["numero_bo"], anchor=False)
    status = bo["status_envio_sisp"] or "PENDENTE"
    total = f"{bo['score_total'] or 0:,}".replace(",", ".")
    resumo_prioridade = f"{bo['classe_prioridade']} · {total} pontos" if bo["classe_prioridade"] else "Sem prioridade"
    situacao = f"{resumo_prioridade} · {status}"
    if bo["versao_skill"]:
        situacao += f" · Instruções v{bo['versao_skill']}"
    st.caption(situacao)
    with st.expander("Dados do registro e análise", expanded=True):
        dados = sem_repeticoes({**dict(bo), **campos_originais(bo["texto_completo"], bo["natureza"])})
        exibir_campos(dados, REGISTRO, "bo-registro")
        exibir_campos(dados, ANALISE, "bo-analise", campos_importantes(bo))
        mostrar_pdf(bo["link_pdf"])
    with st.expander("Síntese"):
        st.text(bo["texto_resumido"] or ("Aguardando análise" if bo["texto_completo"] else "Texto integral indisponível"))
    with st.expander("Texto integral extraído"):
        st.text(bo["texto_completo"] or "Extração pendente")


@st.fragment
def revisar_prioridade(bo, banco_unidade):
    chave = f"{banco_unidade.parent.name}_{bo['id']}_{bo['revisao']}"
    bloqueado = bo["status_envio_sisp"] in ("EM_ENVIO", "CONFERIR_SISP", "ENVIADO", "DESPACHADO_MANUALMENTE")
    with st.expander("Critérios de prioridade · Revisar pontuação", expanded=True):
        colunas = st.columns(3)
        notas = {}
        for i, campo in enumerate(NOTAS):
            coluna = colunas[i % len(colunas)]
            if bloqueado and bo[campo] is None:
                coluna.caption(f"{CRITERIOS[campo]} · Sem nota")
            else:
                notas[campo] = coluna.slider(CRITERIOS[campo], 0, 1000, int(bo[campo] or 0),
                                              key=f"{campo}_{chave}", disabled=bloqueado)
        total = sum(notas.values())
        classe = prioridade(total)
        if notas:
            st.caption(f"{total:,} pontos · {classe}".replace(",", "."))
        if not bloqueado:
            mudou = any(notas[campo] != (bo[campo] or 0) for campo in NOTAS)
            if st.button("Salvar pontuação", key=f"salvar_pontos_{chave}", disabled=not mudou):
                try:
                    gravar(banco_unidade, bo, {**notas, "score_total": total, "classe_prioridade": classe})
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.rerun()
        if bo["fundamentacao_triagem"]:
            st.markdown("**Fundamentação da triagem**")
            st.text(bo["fundamentacao_triagem"])
        if any(valor_informado(bo[campo]) for campo in CONFIANCA):
            st.markdown("**Confiança por critério**")
            exibir_campos(bo, CONFIANCA, "bo-analise")


def marcar_minuta(chave, opcoes):
    if st.session_state[chave]:
        for outra in opcoes:
            if outra != chave:
                st.session_state[outra] = False


def cadastrar_destinatario(chave):
    with st.form(chave, clear_on_submit=True):
        cargo = st.text_input("Cargo")
        nome = st.text_input("Nome no SISP", key=f"{chave}_nome")
        cpf = st.text_input("CPF")
        cadastrar = st.form_submit_button("Cadastrar destinatário")
    if not cadastrar:
        return None
    nome = nome.strip()
    if not nome:
        st.error("Informe o nome do destinatário no SISP.")
        return None
    with abrir(DB) as db:
        db.execute("INSERT INTO destinatarios(nome_exibicao,cargo,cpf) VALUES(?,?,?)",
                   (nome, cargo.strip(), cpf.strip()))
    return nome


@st.fragment
def revisar_bo(bo, banco_unidade):
    status = bo["status_envio_sisp"] or "PENDENTE"
    id_ficha = f"{banco_unidade.parent.name}_{bo['id']}"
    chave = f"{id_ficha}_{bo['revisao']}"
    if status in ("EM_ENVIO", "CONFERIR_SISP"):
        st.warning(f"{status} · {bo['erro_envio'] or 'Acompanhe o enviador.'}")
        conferido = st.checkbox("Encerrei a rodada e conferi a situação deste BO no SISP.", key="conferir"+chave)
        for rotulo, resultado in [("Confirmar que já foi remetido", "ENVIADO"),
                                  ("Confirmar que falta remeter e devolver à revisão", "PENDENTE")]:
            if st.button(rotulo, disabled=not conferido):
                alteracoes = {"status_envio_sisp": resultado, "erro_envio": None}
                if resultado == "PENDENTE":
                    alteracoes["decisao_bo"] = ""
                gravar(banco_unidade, bo, alteracoes)
                st.rerun()
        return
    if status in ("ENVIADO", "DESPACHADO_MANUALMENTE"):
        st.write(f"{status} · {bo['decisao_bo'] or ''} · {bo['destinatario'] or 'Sem destinatário'}")
        if bo["despacho_aprovado"] in (1, 2, 3):
            st.text(bo[f"despacho_{bo['despacho_aprovado']}"])
        return
    if bo["erro_envio"]:
        st.warning(bo["erro_envio"])
    campos_minuta = ("despacho_1", "despacho_2", "despacho_3", "tipo_despacho_1",
                     "tipo_despacho_2", "tipo_despacho_3", "despacho_aprovado", "destinatario", "decisao_bo", "status_envio_sisp")
    # A gravação das notas sozinha não reinicia a edição das minutas.
    versao_minutas = hashlib.sha256(repr(tuple(bo[campo] for campo in campos_minuta)).encode()).hexdigest()
    chave_edicao = f"{id_ficha}_{versao_minutas}"
    chaves_opcoes = tuple(f"escolher_{i}_{chave_edicao}" for i in range(1, 4))
    campos = {}
    opcao = None
    for i, (coluna, chave_opcao) in enumerate(zip(st.columns(3), chaves_opcoes), 1):
        if chave_opcao not in st.session_state:
            st.session_state[chave_opcao] = bo["despacho_aprovado"] == i
        avaliacao = bo[f"avaliacao_minuta_{i}"]
        with coluna.container(border=True, key=f"cartao_minuta_{i}_{avaliacao or 'sem_avaliacao'}"):
            if avaliacao == "sugerida":
                st.markdown(":blue[**Opção sugerida pela IA**]")
            elif avaliacao == "inadequada":
                st.markdown(":red[**Inadequada segundo a IA**]")
            tipo_col, escolha = st.columns([3, 1.5], vertical_alignment="center")
            campo_tipo, campo_texto = f"tipo_despacho_{i}", f"despacho_{i}"
            tipo = TIPOS[i-1]
            tipo_col.markdown(f"**Tipo:** {tipo}")
            if bo[campo_tipo] and bo[campo_tipo] != tipo and bo[campo_texto]:
                tipo_col.caption(f"Tipo registrado anteriormente: {bo[campo_tipo]}")
            campos[campo_tipo] = tipo
            if escolha.checkbox(f"Escolher {i}", key=chave_opcao, on_change=marcar_minuta,
                                args=(chave_opcao, chaves_opcoes)):
                opcao = i
            campos[campo_texto] = st.text_area(f"Minuta {i}", bo[campo_texto] or "", height=270,
                                               key=f"{campo_texto}_{chave_edicao}")
    col_destino, col_adicionar, _ = st.columns([5, 1.8, 4.2], vertical_alignment="bottom")
    chave_destino = f"destino_{chave_edicao}"
    with col_adicionar.popover("Adicionar", icon=":material/add:"):
        st.markdown("**Adicionar destinatário**")
        novo = cadastrar_destinatario(f"novo_destinatario_{id_ficha}")
    if novo:
        st.session_state[chave_destino] = novo
        st.rerun()
    with abrir(DB) as db:
        nomes = [r[0] for r in db.execute("SELECT nome_exibicao FROM destinatarios ORDER BY nome_exibicao")]
    destinos = list(dict.fromkeys(["", *nomes, bo["destinatario"] or ""]))
    if st.session_state.get(chave_destino) not in destinos:
        st.session_state[chave_destino] = bo["destinatario"] or ""
    destino = col_destino.selectbox("Destinatário", destinos, format_func=lambda v: v or "Sem destinatário",
                                  key=chave_destino)
    a, b, c = st.columns([1, 1.3, 1])
    salvar = a.button("Salvar para revisão")
    pronto = b.button("Aprovar e colocar na fila de remessa", type="primary")
    manual = c.button("Registrar despacho manual")
    if salvar or pronto or manual:
        if pronto and not (opcao and campos[f"despacho_{opcao}"].strip()):
            st.error("Escolha uma minuta com texto preenchido para liberar a remessa.")
            return
        decisao = TIPOS[opcao-1] if opcao and (pronto or manual) else ""
        campos.update(despacho_aprovado=opcao, decisao_bo=decisao, destinatario=destino,
                      erro_envio=None,
                      status_envio_sisp="PRONTO_PARA_ENVIAR" if pronto else "DESPACHADO_MANUALMENTE" if manual else "PENDENTE")
        gravar(banco_unidade, bo, campos)
        st.rerun()
    with st.expander("Excluir BO do banco local"):
        confirmar = st.checkbox("Confirmo a exclusão deste registro", key="excluir_"+chave)
        if st.button("Excluir BO", disabled=not confirmar):
            with abrir(banco_unidade) as db:
                db.execute("DELETE FROM bos WHERE id=? AND revisao=?", (bo["id"], bo["revisao"]))
            st.rerun()


def excluir_bos_em_lote(banco_unidade, visiveis, chave_resultado):
    unidade = banco_unidade.parent.name
    candidatos = {bo["numero_bo"]: (bo["id"], bo["numero_bo"], bo["revisao"]) for bo in visiveis
                  if bo["status_envio_sisp"] not in STATUS_PROTEGIDOS_EXCLUSAO}
    with st.expander("Excluir BOs em lote"):
        st.caption("A exclusão remove registros do banco local da unidade selecionada.")
        if not candidatos:
            st.info("Nenhum BO desta lista está disponível para exclusão.")
            return
        numeros = st.multiselect("BOs para excluir", list(candidatos), key=f"exclusao_lote_bos_{unidade}")
        selecionados = tuple(sorted(candidatos[numero] for numero in numeros if numero in candidatos))
        total = len(selecionados)
        if not total:
            return
        versao = hashlib.sha256(repr(selecionados).encode()).hexdigest()
        chave = f"exclusao_lote_{unidade}_{versao}"
        confirmar = st.checkbox(f"Confirmo a exclusão de {total} BO(s)", key=f"{chave}_confirmar")
        if st.button("Excluir BOs selecionados", key=chave, disabled=not confirmar):
            with abrir(banco_unidade) as db:
                excluidos = excluir_bos(db, selecionados)
            st.session_state[chave_resultado] = excluidos
            st.rerun()


def painel():
    a, b, c = st.columns(3, vertical_alignment="bottom")
    with abrir(DB) as db:
        unidades = listar_unidades(db)
    if st.session_state.get("unidade_sisp") not in unidades:
        st.session_state.pop("unidade_sisp", None)
    unidade = a.selectbox("Unidade do SISP", unidades, index=None, key="unidade_sisp",
                          placeholder="Selecione a unidade",
                          help="Cadastre novas unidades em Configurações → Unidades policiais.")
    banco_unidade = caminho_banco_unidade(DB, unidade) if unidade else None
    aprovados = 0
    if banco_unidade:
        iniciar(banco_unidade, somente_bos=True)
        with abrir(banco_unidade) as db:
            aprovados = db.execute(f"SELECT count(*) FROM bos WHERE {PRONTO_PARA_REMESSA}").fetchone()[0]
    if a.button("Obter registros desta unidade", disabled=not unidade):
        iniciar_sisp("raspador_sisp_desta_un.py", unidade=unidade, banco_unidade=banco_unidade)
    if b.button("Obter recebidos de outra unidade", disabled=not unidade):
        iniciar_sisp("raspador_sisp_outras_un.py", unidade=unidade, banco_unidade=banco_unidade)
    with c:
        st.caption("Enviar aprovados ao SISP")
        if aprovados:
            st.caption(f"{aprovados} BO(s) aprovado(s) na unidade")
        elif unidade:
            st.caption("Nenhum BO aprovado. Use Aprovar e colocar na fila de remessa na ficha do BO.")
        for fila, rotulo in (("registros", "Enviar registros desta unidade"),
                             ("recebidos", "Enviar recebidos de outra unidade")):
            if st.button(rotulo, disabled=not aprovados):
                iniciar_sisp("enviador_sisp.py", unidade=unidade, banco_unidade=banco_unidade, fila_remessa=fila)
    if banco_unidade is None:
        st.info("Selecione a unidade do SISP para ver e trabalhar com seus BOs.")
        return
    col_limite, col_processar = st.columns([1, 3], vertical_alignment="bottom")
    limite = col_limite.number_input("BOs por rodada", min_value=1, value=5)
    if col_processar.button("Processar pendentes com Codex"):
        processar(limite, banco_unidade)
    lista, detalhe = st.columns([1, 1.7], gap="medium")
    lista.subheader("Lista de BOs", anchor=False)
    chave_resultado = f"exclusao_lote_resultado_{banco_unidade.parent.name}"
    excluidos = st.session_state.pop(chave_resultado, None)
    if excluidos:
        lista.success(f"{excluidos} BO(s) excluído(s) do banco local.")
    busca = lista.text_input("Buscar nos campos dos BOs").casefold().strip()
    decididos = lista.checkbox("Mostrar BOs já decididos")
    campos = "*" if busca else "id, numero_bo, revisao, classe_prioridade, status_envio_sisp, decisao_bo"
    with abrir(banco_unidade) as db:
        bos = db.execute(f"SELECT {campos} FROM bos ORDER BY score_total DESC, id DESC").fetchall()
    visiveis = []
    for bo in bos:
        status = bo["status_envio_sisp"]
        concluido = status in ("ENVIADO", "DESPACHADO_MANUALMENTE")
        em_fila = status in ("CONFERIR_SISP", "EM_ENVIO", "ERRO", "PRONTO_PARA_ENVIAR")
        if not decididos and (concluido or (bo["decisao_bo"] and not em_fila)):
            continue
        if not busca or any(busca in str(v).casefold() for v in bo if v is not None):
            visiveis.append(bo)
    if not visiveis:
        lista.info("Nenhum BO nesta seleção.")
        return
    with lista:
        st.caption(f"{len(visiveis)} BO(s) · Maior prioridade primeiro · Clique em uma linha ou use ↑ ↓")
        escolhido = selecionar_bo(visiveis, banco_unidade.parent.name)
        excluir_bos_em_lote(banco_unidade, visiveis, chave_resultado)
    with abrir(banco_unidade) as db:
        bo = db.execute("SELECT * FROM bos WHERE id=?", (escolhido,)).fetchone()
    if bo is None:
        detalhe.info("O BO selecionado foi removido. Selecione outro na lista.")
        return
    with detalhe:
        with st.container(height=680, key=f"ficha_{escolhido}"):
            ficha(bo)
    with st.expander("Minutas e decisão", expanded=True):
        st.caption(f"BO {bo['numero_bo']}")
        revisar_bo(bo, banco_unidade)
    revisar_prioridade(bo, banco_unidade)


def mostrar_proposta(pedido, base, vigente):
    original = json.loads(pedido["proposta"])
    proposta = proposta_em_trechos(base, original)
    alteracoes = proposta["alteracoes"]
    st.markdown("**Alterações propostas**")
    st.write(proposta["justificativa"])
    if "alteracoes" not in original:
        st.caption("Preparar a proposta novamente permite revisar o pedido no formato por trechos.")
    rotulos = {"base": "Skill de análise", "orientacoes": "Orientações complementares"}
    for mudanca in alteracoes:
        if mudanca["trecho_atual"] == mudanca["trecho_proposto"]:
            continue
        st.markdown(f"**{rotulos[mudanca['alvo']]}**")
        antes, depois = st.columns(2)
        for coluna, titulo, campo, vazio in (
            (antes, "Texto atual", "trecho_atual", "Novo trecho"),
            (depois, "Texto proposto", "trecho_proposto", "Remover trecho"),
        ):
            coluna.caption(titulo)
            if mudanca[campo]:
                coluna.code(mudanca[campo], language=None, wrap_lines=True)
            else:
                coluna.caption(vazio)
    if pedido["publicada"]:
        return
    if base["id"] != vigente["id"]:
        st.info(f"Esta proposta foi preparada para a v{base['id']}. Prepare-a novamente para a versão vigente.")
        return
    chave = f"{pedido['id']}_{hashlib.sha256(pedido['proposta'].encode()).hexdigest()}"
    with st.expander("Ajustar proposta"):
        with st.form(f"ajustar_{chave}"):
            revisadas = []
            for i, mudanca in enumerate(alteracoes, 1):
                texto = st.text_area(f"Texto proposto · {rotulos[mudanca['alvo']]} ({i})",
                                     value=mudanca["trecho_proposto"], key=f"trecho_{chave}_{i}")
                revisadas.append({**mudanca, "trecho_proposto": texto})
            justificativa = st.text_input("Justificativa", value=proposta["justificativa"])
            if st.form_submit_button("Salvar ajustes da proposta"):
                if not justificativa.strip():
                    raise ValueError("Informe a justificativa da mudança.")
                revisada = {"alteracoes": revisadas, "justificativa": justificativa.strip()}
                with abrir(DB) as db:
                    salvar_proposta(db, pedido["id"], base["id"], pedido["proposta"], revisada)
                st.rerun()
    resultado = aplicar_alteracoes(base, proposta)
    mudou = any(resultado[campo] != base[campo] for campo in resultado)
    if not mudou:
        st.caption("A proposta precisa alterar ao menos um trecho para ser publicada.")
    if st.button("Publicar proposta revisada", key=f"publicar_{chave}", disabled=not mudou):
        with abrir(DB) as db:
            publicar(db, pedido["id"], pedido["proposta"])
        st.rerun()


def melhorias():
    with abrir(DB) as db:
        vigente = versao_atual(db)
        pedidos = {r["id"]: r for r in db.execute("SELECT * FROM melhorias ORDER BY id DESC")}
        versoes = [dict(r) for r in db.execute("SELECT * FROM versoes_skill ORDER BY id DESC")]
    st.subheader(f"Instruções em uso · v{vigente['id']}")
    with st.expander("Ler as instruções vigentes"):
        st.text(instrucoes_analise(vigente))
    with st.form("novo_pedido", clear_on_submit=True):
        autor = st.text_input("Nome do solicitante")
        pedido = st.text_area("Sugerir melhoria", placeholder="O que acontece hoje e como deveria sair na próxima análise?")
        registrar = st.form_submit_button("Registrar pedido")
    if registrar:
        if autor.strip() and pedido.strip():
            with abrir(DB) as db:
                db.execute("INSERT INTO melhorias(autor,pedido) VALUES(?,?)", (autor.strip(), pedido.strip()))
            st.rerun()
        st.error("Preencha o nome e o pedido.")
    if pedidos:
        pedido_id = st.selectbox("Pedidos registrados", list(pedidos),
                                 format_func=lambda i: f"#{i} · {pedidos[i]['autor']} · {pedidos[i]['pedido'][:80]}")
        p = pedidos[pedido_id]
        st.text(p["pedido"])
        if p["publicada"]:
            st.success(f"Publicada na versão {p['publicada']}.")
        elif st.button("Preparar proposta com Codex"):
            with st.spinner("Preparando a revisão das instruções"):
                proposta = consultar(skill("revisar-instrucoes-bo"), {
                    "regras_base": vigente["base"],
                    "orientacoes_vigentes": vigente["orientacoes"],
                    "pedido": p["pedido"],
                }, PROPOSTA)
            with abrir(DB) as db:
                salvar_proposta(db, p["id"], vigente["id"], p["proposta"], proposta)
            st.rerun()
        if p["proposta"]:
            base = next((v for v in versoes if v["id"] == p["versao_base"]), None)
            if base:
                mostrar_proposta(p, base, vigente)
            else:
                st.info("Versão de origem indisponível. Prepare a proposta novamente.")
    if len(versoes) > 1:
        with st.expander("Histórico e restauração"):
            v = st.selectbox("Versão anterior", versoes[1:], format_func=lambda r: f"v{r['id']} · {r['origem']}")
            st.text(instrucoes_analise(v))
            if st.button("Restaurar esta versão das instruções"):
                with abrir(DB) as db:
                    db.execute("BEGIN IMMEDIATE")
                    if versao_atual(db)["id"] != vigente["id"]:
                        raise ValueError("A versão vigente mudou. Confira o histórico.")
                    db.execute("INSERT INTO versoes_skill(base,orientacoes,origem,base_projeto) VALUES(?,?,?,?)",
                               (v["base"], v["orientacoes"], f"Restauração da v{v['id']}", v["base_projeto"]))
                st.rerun()


def unidades_policiais():
    with st.form("cadastro_unidade", clear_on_submit=True):
        nome = st.text_input("Nome da unidade no SISP", key="nome_nova_unidade",
                             help="Use o nome exibido no seletor de unidades do SISP.")
        cadastrar = st.form_submit_button("Cadastrar unidade")
    if cadastrar:
        try:
            with abrir(DB) as db:
                cadastrar_unidade(db, nome)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.rerun()

    with abrir(DB) as db:
        unidades = listar_unidades(db)
    if not unidades:
        st.info("Nenhuma unidade cadastrada.")
        return
    st.dataframe([{"Unidade": nome} for nome in unidades], hide_index=True)
    lista, acao = st.columns([3, 1], vertical_alignment="bottom")
    unidade = lista.selectbox("Unidade para remover", unidades, index=None, key="excluir_unidade")
    if acao.button("Remover unidade", disabled=not unidade):
        with abrir(DB) as db:
            remover_unidade(db, unidade)
        st.rerun()


def destinatarios():
    if cadastrar_destinatario("cadastro"):
        st.rerun()
    with abrir(DB) as db:
        registros = {r["id"]: r for r in db.execute(
            "SELECT id, nome_exibicao, cargo, cpf FROM destinatarios ORDER BY nome_exibicao"
        )}
    if not registros:
        st.info("Nenhum destinatário cadastrado.")
        return
    st.dataframe([{"Nome no SISP": r["nome_exibicao"], "Cargo": r["cargo"], "CPF": r["cpf"]}
                  for r in registros.values()], hide_index=True)
    lista, acao = st.columns([3, 1], vertical_alignment="bottom")
    dest_id = lista.selectbox("Destinatário para remover", list(registros), index=None,
                             format_func=lambda i: f"{registros[i]['nome_exibicao']} · {registros[i]['cargo'] or 'Sem cargo'}",
                             key="excluir_destinatario")
    if acao.button("Remover destinatário", disabled=dest_id is None):
        with abrir(DB) as db:
            db.execute("DELETE FROM destinatarios WHERE id=?", (dest_id,))
        st.rerun()


def bos_anteriores():
    with abrir(DB) as db:
        anteriores = {r["numero_bo"]: r for r in listar_bos_anteriores(db)}
        unidades = listar_unidades(db)
    if not anteriores:
        st.info("Nenhum BO anterior aguardando atribuição.")
        return
    st.caption("Confira a unidade que deve receber cada BO do banco anterior. A unidade no registro pode ser a de origem.")
    with st.form("atribuir_bos_anteriores", clear_on_submit=True):
        unidade = st.selectbox("Unidade de destino", unidades, index=None)
        numeros = st.multiselect("BOs anteriores", list(anteriores), format_func=lambda numero: " · ".join(
            item for item in (numero, anteriores[numero]["data_hora"], anteriores[numero]["unidade"]) if item
        ))
        atribuir = st.form_submit_button("Atribuir BOs à unidade")
    if atribuir:
        if not unidade or not numeros:
            st.error("Selecione a unidade de destino e os BOs para atribuir.")
        else:
            try:
                atribuir_bos_anteriores(DB, unidade, numeros)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.rerun()


def configuracoes():
    unidades, policiais, anteriores = st.tabs(
        ["Unidades policiais", "Policiais destinatários", "BOs anteriores"]
    )
    with unidades:
        unidades_policiais()
    with policiais:
        destinatarios()
    with anteriores:
        bos_anteriores()


def _alternar_provedor_login(ativo, outro):
    if st.session_state.get(ativo):
        st.session_state[outro] = False


def conexao_outlook():
    login = ler_config_login()
    if "usar_outlook_login" not in st.session_state:
        st.session_state["usar_outlook_login"] = not (
            login["google_client_id"] and login["google_client_secret"] and not login["outlook_client_id"]
        )
    st.checkbox(
        "Usar Outlook para preencher o código de uso único do SISP",
        key="usar_outlook_login",
        on_change=_alternar_provedor_login,
        args=("usar_outlook_login", "usar_google_login"),
        help="Use um registro do aplicativo com a permissão delegada Mail.Read.",
    )
    with st.form("config_login_outlook"):
        cpf = st.text_input("CPF para o login do SISP", type="password", value=login["cpf"], key="cpf_sisp_login")
        client_id = st.text_input("ID do aplicativo (cliente) do Microsoft Entra",
                                  value=login["outlook_client_id"], key="outlook_client_id")
        salvar = st.form_submit_button("Salvar configuração")
        testar = st.form_submit_button("Testar conexão com Outlook")
        st.caption(f'O teste consulta o assunto e a data de recebimento da mensagem “{ASSUNTO_TESTE}”.')
    if salvar:
        salvar_config_login(cpf, client_id)
        st.success("Configuração de login salva nesta estação.")
    if testar:
        with st.spinner("Conclua a autorização da Microsoft no navegador desta estação."):
            recebida = testar_outlook(client_id)
        if recebida is None:
            st.info(f'Outlook conectado. A mensagem “{ASSUNTO_TESTE}” não foi encontrada nesta conta.')
        else:
            st.success(f'Outlook conectado. Mensagem “{ASSUNTO_TESTE}” recebida em {recebida:%d/%m/%Y às %H:%M UTC}.')


def conexao_google():
    login = ler_config_login()
    if "usar_google_login" not in st.session_state:
        st.session_state["usar_google_login"] = bool(
            login["google_client_id"] and login["google_client_secret"] and not login["outlook_client_id"]
        )
    st.checkbox(
        "Usar Google (Gmail) para preencher o código de uso único do SISP",
        key="usar_google_login",
        on_change=_alternar_provedor_login,
        args=("usar_google_login", "usar_outlook_login"),
        help="Use credenciais OAuth de aplicativo para computador com a Gmail API ativada e escopo somente leitura.",
    )
    with st.form("config_login_google"):
        cpf = st.text_input("CPF para o login do SISP", type="password", value=login["cpf"], key="cpf_sisp_login_google")
        client_id = st.text_input(
            "ID do cliente (Client ID) do Google",
            value=login["google_client_id"],
            key="google_client_id",
            placeholder="1234567890-xxxx.apps.googleusercontent.com",
        )
        client_secret = st.text_input(
            "Chave secreta do cliente (Client Secret)",
            type="password",
            value=login["google_client_secret"],
            key="google_client_secret",
        )
        salvar = st.form_submit_button("Salvar configuração do Google")
        testar = st.form_submit_button("Testar conexão com Google")
        st.caption(f'O teste consulta o assunto e a data de recebimento da mensagem “{ASSUNTO_TESTE}”.')
    if salvar:
        salvar_config_login(cpf=cpf, google_client_id=client_id, google_client_secret=client_secret)
        st.success("Configuração do Google salva nesta estação.")
    if testar:
        with st.spinner("Conclua a autorização do Google no navegador desta estação."):
            recebida = testar_google(client_id, client_secret)
        if recebida is None:
            st.info(f'Google conectado. A mensagem “{ASSUNTO_TESTE}” não foi encontrada nesta conta.')
        else:
            st.success(f'Google conectado. Mensagem “{ASSUNTO_TESTE}” recebida em {recebida:%d/%m/%Y às %H:%M UTC}.')
    with st.expander("Como configurar sua conta Google (Gmail API)"):
        st.markdown(
            "1. Acesse o [Google Cloud Console](https://console.cloud.google.com/) e crie um projeto (ex.: `Despachador BOs`).\n"
            "2. Em **APIs e serviços → Biblioteca**, pesquise por **Gmail API** e clique em **Ativar**.\n"
            "3. Em **Google Auth Platform → Público-alvo** (ou *Tela de permissão OAuth*), escolha **Externo**, "
            "mantenha o app em modo **Teste** e adicione o seu próprio e-mail Gmail em **Usuários de teste**.\n"
            "4. Em **Acesso a dados** (ou *Escopos*), adicione `https://www.googleapis.com/auth/gmail.readonly`.\n"
            "5. Em **Clientes** (ou *Credenciais → Criar credenciais → ID do cliente OAuth*), escolha **App para computador** "
            "(Desktop app) e copie o **ID do cliente** e a **Chave secreta do cliente** para os campos acima.\n"
            "6. Salve e clique em **Testar conexão com Google**. Se o Google exibir o aviso de app não verificado "
            "(normal em modo Teste), clique em **Avançado → Acessar (não seguro)** para autorizar o seu próprio projeto."
        )


def login_facilitado():
    outlook, google = st.tabs(["Outlook", "Google"])
    with outlook:
        conexao_outlook()
    with google:
        conexao_google()


def main():
    st.set_page_config(page_title="Despachador de BOs", layout="wide")
    iniciar(DB)
    st.html(ESTILO)
    st.title("Despachador de BOs")
    painel_bo, instrucoes, cadastro, login = st.tabs(
        ["BOs e despachos", "Aprimoramento das instruções", "Configurações", "Login em duas etapas facilitado"]
    )
    for aba, render in [(painel_bo, painel), (instrucoes, melhorias), (cadastro, configuracoes),
                        (login, login_facilitado)]:
        with aba:
            try:
                render()
            except (OSError, RuntimeError, ValueError) as exc:
                st.error(str(exc))


if __name__ == "__main__":
    main()
