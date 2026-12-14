import re
from time import monotonic

from selenium.common.exceptions import (ElementClickInterceptedException, StaleElementReferenceException,
                                        TimeoutException, WebDriverException)
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from login_sisp import ativar_aba, aguardar_fila_automatica, localizar_aba
from navegador_sisp import aguardar_fechamento_do_sisp


_ROTULO_PAGINA = ("translate(normalize-space(concat(@aria-label, ' ', @title)), "
                  "'ABCDEFGHIJKLMNOPQRSTUVWXYZÁÉÍÓÚ', 'abcdefghijklmnopqrstuvwxyzáéíóú')")
_TEXTO_PAGINA = "translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZÁÓ', 'abcdefghijklmnopqrstuvwxyzáó')"
_LINHAS_POR_PAGINA = 10
_CONTADOR_PENDENTES = re.compile(r"Pendentes\s*\(([\d.]+)\)")
_CONFIRMACAO_FILA_VAZIA = 60
_TEMPO_CARGA_INICIAL = 120
# A busca parte da tabela de Pendentes e termina antes da próxima seção da fila.
_CONTROLES_APOS_TABELA = (
    "following::*[self::table or "
    "((self::h4 or self::h5) and (starts-with(normalize-space(.), 'Pendentes') "
    "or starts-with(normalize-space(.), 'Resolvidos'))) or "
    "((self::a or self::button or @role='button' or "
    "(self::span and contains(concat(' ', normalize-space(@class), ' '), ' page-link '))) and ("
    f"contains({_ROTULO_PAGINA}, 'next') or contains({_ROTULO_PAGINA}, 'próxim') "
    f"or contains({_ROTULO_PAGINA}, 'proxim') or @rel='next' "
    f"or {_TEXTO_PAGINA}='próxima página' or {_TEXTO_PAGINA}='próxima' "
    f"or {_TEXTO_PAGINA}='próximo' or {_TEXTO_PAGINA}='next' "
    "or normalize-space(.)='»' or normalize-space(.)='›' or normalize-space(.)='⟩' "
    "or (normalize-space(.) != '' and translate(normalize-space(.), '0123456789', '')='' "
    "and parent::li[preceding-sibling::li[1][@aria-current='page' or *[@aria-current='page'] "
    "or contains(concat(' ', normalize-space(@class), ' '), ' active ')]])))]"
)


def aba_fila_ativa(driver, localizador, filtro_ativo=None):
    aba = localizar_aba(driver, localizador)
    if aba is None or aba.get_attribute("aria-selected") != "true":
        return None
    if filtro_ativo is not None and not filtro_ativo(driver):
        return None
    return aba


def painel_da_aba(driver, aba):
    painel_id = aba.get_attribute("aria-controls")
    if painel_id:
        for painel in driver.find_elements(By.ID, painel_id):
            if painel.is_displayed():
                return painel
    paineis = driver.find_elements(By.CSS_SELECTOR, "#tab-tramitacoes .tab-pane.active")
    return next((painel for painel in paineis if painel.is_displayed()), None)


def encontrar_pendentes(driver, localizador, filtro_ativo=None, espera=0):
    """Procura a tabela no cartão de pendentes da aba ativa."""
    def localizar(d):
        aba = aba_fila_ativa(d, localizador, filtro_ativo)
        if aba is None:
            return False
        painel = painel_da_aba(d, aba)
        escopos = (painel, d) if painel is not None else (d,)
        for escopo in escopos:
            cartoes = escopo.find_elements(By.CSS_SELECTOR, "boin-listagem-tramitacoes[titulo='Pendentes']")
            for cartao in cartoes:
                if cartao.is_displayed():
                    resultado = _linhas_pendentes(cartao)
                    if resultado:
                        return resultado
            for titulo in escopo.find_elements(By.CSS_SELECTOR, "h5.card-title, h4.card-title"):
                rotulo = " ".join(titulo.text.split())
                if not titulo.is_displayed() or not re.fullmatch(r"Pendentes(?:\s*\([\d.]+\))?", rotulo):
                    continue
                cartoes = titulo.find_elements(By.XPATH,
                    "./ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' card-body ')][1]")
                if cartoes:
                    if re.fullmatch(r"Pendentes\s*\(0\)", rotulo):
                        return cartoes[0], None, []
                    resultado = _linhas_pendentes(cartoes[0])
                    if resultado:
                        return resultado
        return False

    try:
        return WebDriverWait(driver, espera, ignored_exceptions=(StaleElementReferenceException,)).until(localizar)
    except TimeoutException:
        return None, None, []


def _linhas_pendentes(cartao):
    for tabela in cartao.find_elements(By.CSS_SELECTOR, "table.tabela-padrao"):
        if tabela.is_displayed():
            linhas = [linha for linha in tabela.find_elements(By.CSS_SELECTOR, "tbody tr")
                      if linha.is_displayed() and linha.text.strip()]
            if linhas:
                return cartao, tabela, linhas
    return None


def _assinatura_pagina(linhas):
    return tuple(" ".join(linha.text.split()) for linha in linhas)


def _total_pendentes(cartao):
    if cartao is not None:
        for titulo in cartao.find_elements(By.CSS_SELECTOR, "h5.card-title, h4.card-title"):
            contador = _CONTADOR_PENDENTES.fullmatch(" ".join(titulo.text.split()))
            if contador and titulo.is_displayed():
                return int(contador[1].replace(".", ""))
    return None


def _aguardar_pagina_completa(driver, buscar_fila, linhas_conferidas, assinatura_esperada=None):
    ultimas = None
    vazia_desde = None
    primeira_leitura = linhas_conferidas == 0 and assinatura_esperada is None

    def pagina_completa(d):
        nonlocal ultimas, vazia_desde
        try:
            cartao, _, linhas = buscar_fila(d, silent=True, espera=0)
            total = _total_pendentes(cartao)
            assinatura = _assinatura_pagina(linhas)
            if total == 0 and not assinatura and primeira_leitura and cartao is not None:
                ultimas = None
                if cartao.find_elements(By.XPATH, "ancestor-or-self::*[@aria-busy='true']"):
                    vazia_desde = None
                    return False
                agora = monotonic()
                if vazia_desde is None:
                    vazia_desde = agora
                    print(f"O SISP indica 0 pendentes. Aguardando {_CONFIRMACAO_FILA_VAZIA} s para confirmar a fila vazia.")
                if agora - vazia_desde >= _CONFIRMACAO_FILA_VAZIA:
                    return assinatura, total
                return False
        except StaleElementReferenceException:
            ultimas, vazia_desde = None, None
            return False

        vazia_desde = None
        if (not assinatura or cartao is None or total == 0 or
                (total is not None and len(linhas) < min(_LINHAS_POR_PAGINA, total - linhas_conferidas))):
            ultimas = None
            return False
        # Aguarda duas leituras iguais para descartar linhas transitórias da troca de unidade ou página.
        estado = (assinatura, total)
        if assinatura == assinatura_esperada or ultimas == estado:
            return estado
        ultimas = estado
        return False

    try:
        espera = _TEMPO_CARGA_INICIAL if primeira_leitura else 15
        return WebDriverWait(driver, espera, poll_frequency=1).until(pagina_completa)
    except TimeoutException as exc:
        raise RuntimeError("A tabela de Pendentes não carregou por completo.") from exc


def _controle_seguinte(tabela):
    for elemento in tabela.find_elements(By.XPATH, _CONTROLES_APOS_TABELA):
        if not elemento.is_displayed():
            continue
        if elemento.tag_name in ("table", "h4", "h5"):
            break
        return elemento
    return None


def avancar_pendentes(driver, buscar_fila, clicar):
    _, tabela, linhas = buscar_fila(driver, silent=True)
    if not linhas:
        return False
    antes = _assinatura_pagina(linhas)
    botao = _controle_seguinte(tabela)
    if botao is None:
        return False
    pai = botao.find_element(By.XPATH, "./..")
    classes = f"{botao.get_attribute('class') or ''} {pai.get_attribute('class') or ''}"
    if (not botao.is_enabled() or "disabled" in classes.split() or
            any(controle.get_attribute("aria-disabled") == "true" for controle in (botao, pai))):
        return False
    if not clicar(driver, botao, "Próxima página de Pendentes"):
        raise RuntimeError("Não consegui clicar para avançar na fila de Pendentes.")

    def pagina_nova(d):
        _, _, novas = buscar_fila(d, silent=True, espera=0)
        return novas and _assinatura_pagina(novas) != antes

    try:
        WebDriverWait(driver, 15, ignored_exceptions=(StaleElementReferenceException,)).until(pagina_nova)
    except TimeoutException as exc:
        raise RuntimeError("O SISP não exibiu a próxima página de Pendentes após o clique.") from exc
    return True


def coletar_pagina_pendentes(driver, buscar_fila, extrair, clicar, bos_processados, pagina, linhas_conferidas):
    assinatura, total_pendentes = _aguardar_pagina_completa(driver, buscar_fila, linhas_conferidas)
    resultados = []
    for indice in range(len(assinatura)):
        info = extrair(driver, indice, len(assinatura), bos_processados)
        if info is not None:
            resultados.append(info)
        # Confere a página após voltar do detalhe, inclusive na primeira página.
        for tentativa in range(pagina):
            atuais, _ = _aguardar_pagina_completa(driver, buscar_fila, linhas_conferidas, assinatura)
            if atuais == assinatura:
                break
            if tentativa == pagina - 1 or not avancar_pendentes(driver, buscar_fila, clicar):
                raise RuntimeError(f"Não consegui recuperar a página {pagina} de Pendentes após abrir um BO.")
    return resultados, len(assinatura), total_pendentes


def coletar_paginas_pendentes(driver, bos_processados, coletar_pagina, avancar):
    pagina, baixados, linhas_conferidas = 1, 0, 0
    esperado = None
    try:
        while True:
            print(f"\n===== Processando página {pagina} =====")
            resultados, linhas, contador = coletar_pagina(driver, bos_processados, pagina, linhas_conferidas)
            baixados += len(resultados)
            linhas_conferidas += linhas
            if contador is not None:
                esperado = contador
            if esperado is not None:
                print(f"Linhas conferidas: {linhas_conferidas} de {esperado} pendentes no SISP.")
                if linhas_conferidas == esperado:
                    break
                if linhas_conferidas > esperado:
                    raise RuntimeError("A quantidade de pendentes mudou durante a coleta.")
            if not linhas or not avancar(driver):
                if esperado is not None and linhas_conferidas < esperado:
                    raise RuntimeError(f"A fila indica {esperado} pendentes, mas não consegui avançar após conferir "
                                       f"{linhas_conferidas} linhas.")
                break
            pagina += 1
    except RuntimeError as exc:
        print(f"\n⚠️ Coleta interrompida na página {pagina}. {exc} Os BOs já baixados foram preservados.")
    else:
        print(f"\n✅ Coleta finalizada. Linhas conferidas: {linhas_conferidas}. BOs baixados nesta rodada: {baixados}.")


def voltar_aos_pendentes(driver, buscar_fila, localizador, selecionar_filtro=None):
    def fila_reaberta(d):
        if not ativar_aba(localizar_aba(d, localizador)):
            return False
        if selecionar_filtro is not None and not selecionar_filtro(d):
            return False
        return buscar_fila(d, silent=True, espera=0)[0] is not None

    try:
        driver.back()
        transitorios = (ElementClickInterceptedException, StaleElementReferenceException)
        WebDriverWait(driver, 10, ignored_exceptions=transitorios).until(fila_reaberta)
    except WebDriverException:
        print("A fila de pendentes não reapareceu após voltar ao painel do SISP.")


def manter_fila_aberta(driver, fila_identificada, *, navegar=None):
    try:
        if not fila_identificada(driver):
            aguardar_fila_automatica(driver, fila_identificada, navegar=navegar, timeout=12)
    except WebDriverException:
        print("Não consegui reabrir a lista de Pendentes. Confira a tela do SISP.")
    aguardar_fechamento_do_sisp(driver)
