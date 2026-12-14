from datetime import datetime, timezone
import os
from urllib.parse import urlsplit

from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    NoSuchFrameException,
    NoSuchWindowException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.select import Select
from selenium.webdriver.support.ui import WebDriverWait

from google_gmail import buscar_codigo_sisp_gmail, obter_token_gmail
from outlook_graph import buscar_codigo_sisp, obter_token_leitura_email
from rotulos_sisp import normalizar_cpf, normalizar_rotulo

URL_LOGIN = "https://sisp.ciasc.sc.gov.br/portal/login"
HOST_PORTAL = "sisp.ciasc.sc.gov.br"
HOST_LOGIN = "keycloak-prod.prod.okd4.ciasc.sc.gov.br"
HOST_GOV = "sso.acesso.gov.br"
MODULO_BO = "BO Integrados"
ABA_REGISTROS = (By.CSS_SELECTOR, "#REGISTROS_DESTA_UNIDADE[role='tab']")
ABA_ENCAMINHAMENTOS = (By.CSS_SELECTOR, "#ENTRADA[role='tab']")
FILTRO_RECEBIDOS = (By.ID, "entradaRecebidosOutraUnidade")


def _procurar_janela(driver, verificar):
    try:
        atual = driver.current_window_handle
    except NoSuchWindowException:
        atual = None
    janelas = driver.window_handles
    ordem = [atual, *(janela for janela in reversed(janelas) if janela != atual)] if atual else list(reversed(janelas))
    for janela in ordem:
        try:
            driver.switch_to.window(janela)
            resultado = verificar(driver, urlsplit(driver.current_url))
        except NoSuchWindowException:
            continue
        if resultado:
            return resultado
    if atual in driver.window_handles:
        driver.switch_to.window(atual)
    return None


def _origem(url, host):
    return url.scheme == "https" and url.hostname == host and url.port in (None, 443)


def _portal_autenticado(driver, url):
    return (_origem(url, HOST_PORTAL) and url.path.rstrip("/") != "/portal/login"
            and any(campo.is_displayed() for campo in driver.find_elements(By.CSS_SELECTOR, "app-unidade-modulo select")))


def _entrar_no_sisp(driver, url):
    if _origem(url, HOST_LOGIN) and url.path.startswith("/realms/sisp/"):
        return True
    if _portal_autenticado(driver, url):
        return "sessao_ativa"
    if not (_origem(url, HOST_PORTAL) and url.path.rstrip("/") == "/portal/login"):
        return False
    localizadores = (
        (By.CSS_SELECTOR, "app-login .buttons > button.btn.btn-primary"),
        (By.XPATH, "//button[contains(normalize-space(.), 'Entrar no SISP')]"),
    )
    for localizador in localizadores:
        for botao in driver.find_elements(*localizador):
            try:
                if botao.is_displayed() and botao.is_enabled():
                    botao.click()
                    return True
            except (ElementClickInterceptedException, ElementNotInteractableException, StaleElementReferenceException):
                return False
    return False


def _campo_cpf(driver, url):
    if _origem(url, HOST_LOGIN) and url.path.startswith("/realms/sisp/"):
        for campo in driver.find_elements(By.CSS_SELECTOR, "#kc-form-login input[name='username']"):
            if campo.is_displayed() and campo.is_enabled():
                return campo
    return None


def _campo_otp(driver, url):
    if _origem(url, HOST_LOGIN) and url.path.startswith("/realms/sisp/"):
        for campo in driver.find_elements(By.CSS_SELECTOR, "#kc-otp-login-form input[name='otp']"):
            if campo.is_displayed() and campo.is_enabled():
                return campo
    return None


def _cpf_configurado():
    return normalizar_cpf(os.getenv("SISP_USUARIO", ""))


def _client_id_outlook():
    habilitado = os.getenv("SISP_LOGIN_OUTLOOK", "1").strip().casefold()
    if habilitado in ("0", "false", "nao", "não", "off"):
        return ""
    return os.getenv("OUTLOOK_CLIENT_ID", "").strip()


def _credenciais_google():
    habilitado = os.getenv("SISP_LOGIN_GOOGLE", "1").strip().casefold()
    if habilitado in ("0", "false", "nao", "não", "off"):
        return "", ""
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    if client_id and client_secret:
        return client_id, client_secret
    return "", ""


def _enviar_formulario_cpf(driver, campo_cpf):
    for botao in driver.find_elements(
        By.CSS_SELECTOR,
        "#kc-form-login #kc-login, #kc-form-login input[type='submit'], #kc-form-login button[type='submit']",
    ):
        try:
            if botao.is_displayed() and botao.is_enabled():
                botao.click()
                return
        except (ElementClickInterceptedException, ElementNotInteractableException, StaleElementReferenceException):
            continue
    campo_cpf.send_keys(Keys.RETURN)


def _enviar_formulario_otp(driver, campo_otp):
    for botao in driver.find_elements(
        By.CSS_SELECTOR,
        "#kc-otp-login-form #kc-login, #kc-otp-login-form input[type='submit'], #kc-otp-login-form button[type='submit']",
    ):
        try:
            rotulo = normalizar_rotulo(botao.text or botao.get_attribute("value") or "")
            if botao.is_displayed() and botao.is_enabled() and (
                rotulo in ("ok", "entrar", "confirmar", "enviar") or botao.get_attribute("id") == "kc-login"
            ):
                botao.click()
                return
        except (ElementClickInterceptedException, ElementNotInteractableException, StaleElementReferenceException):
            continue
    campo_otp.send_keys(Keys.RETURN)


def _concluir_login_com_email(driver, campo_cpf, nome_provedor, obter_token, buscar_codigo):
    print(f"Autorizando consulta ao {nome_provedor} para obter o código de uso único do SISP...")
    try:
        token = obter_token()
    except (RuntimeError, ValueError) as exc:
        print(f"Não foi possível autorizar o {nome_provedor}: {exc} Conclua o login manualmente no Chrome.")
        return False

    inicio_solicitacao = datetime.now(timezone.utc)
    try:
        _enviar_formulario_cpf(driver, campo_cpf)
        campo_otp = WebDriverWait(driver, 20).until(lambda navegador: _procurar_janela(navegador, _campo_otp))
    except WebDriverException:
        print("A tela do código de uso único não apareceu automaticamente. Conclua o login no Chrome.")
        return False

    print(f"Aguardando o código de uso único do SISP no {nome_provedor}...")
    try:
        codigo = buscar_codigo(token, inicio_solicitacao)
    except (RuntimeError, ValueError) as exc:
        print(f"Não foi possível obter o código do SISP no {nome_provedor}: {exc} Informe o código manualmente no Chrome.")
        return False

    if not codigo:
        print("O código de uso único do SISP não chegou dentro do tempo de espera. Informe-o manualmente no Chrome.")
        return False

    try:
        campo_atual = _procurar_janela(driver, _campo_otp) or campo_otp
        if not (_origem(urlsplit(driver.current_url), HOST_LOGIN) and urlsplit(driver.current_url).path.startswith("/realms/sisp/")):
            return False
        if not campo_atual.get_attribute("value"):
            campo_atual.send_keys(codigo)
        _enviar_formulario_otp(driver, campo_atual)
    except WebDriverException:
        print("Não foi possível enviar o código no Chrome. Conclua o login manualmente.")
        return False

    print("Código de uso único preenchido e enviado ao SISP.")
    return True


def _concluir_login_com_outlook(driver, campo_cpf, client_id):
    return _concluir_login_com_email(
        driver,
        campo_cpf,
        "Outlook",
        lambda: obter_token_leitura_email(client_id),
        buscar_codigo_sisp,
    )


def _concluir_login_com_google(driver, campo_cpf, client_id, client_secret):
    return _concluir_login_com_email(
        driver,
        campo_cpf,
        "Google",
        lambda: obter_token_gmail(client_id, client_secret),
        buscar_codigo_sisp_gmail,
    )


def abrir_login_sisp(driver):
    """Abre a entrada oficial, preenche o CPF e, se configurado, conclui o código via Outlook ou Google."""
    print("Abrindo a tela de entrada do SISP no Chrome.")
    try:
        driver.get(URL_LOGIN)
        estado = WebDriverWait(driver, 15).until(lambda navegador: _procurar_janela(navegador, _entrar_no_sisp))
        if estado == "sessao_ativa":
            print("O navegador já está autenticado no SISP.")
            return
    except WebDriverException:
        print("O clique em Entrar no SISP não foi confirmado. Se o botão estiver visível, clique nele no Chrome.")

    cpf = _cpf_configurado()
    campo = None
    if cpf:
        try:
            campo = WebDriverWait(driver, 8).until(lambda navegador: _procurar_janela(navegador, _campo_cpf))
            if not campo.get_attribute("value"):
                campo.send_keys(cpf)
        except WebDriverException:
            print("Se precisar, preencha o CPF diretamente no Chrome.")

    if campo is not None:
        client_id = _client_id_outlook()
        if client_id:
            if _concluir_login_com_outlook(driver, campo, client_id):
                return
        else:
            google_id, google_secret = _credenciais_google()
            if google_id and google_secret:
                if _concluir_login_com_google(driver, campo, google_id, google_secret):
                    return
    print("No Chrome, escolha Entrar com gov.br ou use Entrar com o CPF e informe o código recebido.")


def _preencher_cpf_gov(driver, url, cpf):
    if not _origem(url, HOST_GOV) or url.path.rstrip("/") != "/login":
        return False
    seletores = ("input:not([type='password']):not([readonly]):is(#accountId, [name='accountId'], "
                 "#cpf, [name='cpf'], [placeholder*='CPF' i])")
    campos = [campo for campo in driver.find_elements(By.CSS_SELECTOR, seletores)
              if campo.is_displayed() and campo.is_enabled()]
    if len(campos) != 1:
        return False
    if not campos[0].get_attribute("value"):
        campos[0].send_keys(cpf)
    return True


def _monitorar_acesso(verificar):
    cpf = _cpf_configurado()
    cpf_reconhecido = object()

    def inspecionar(driver, url):
        nonlocal cpf
        try:
            if cpf and _preencher_cpf_gov(driver, url, cpf):
                cpf = ""
                return cpf_reconhecido
            return verificar(driver, url)
        except (StaleElementReferenceException, ElementNotInteractableException):
            return False

    def avaliar(driver):
        if not driver.window_handles:
            raise NoSuchWindowException()
        return _procurar_janela(driver, inspecionar) is True

    return avaliar


def _opcao_portal(driver, rotulo):
    alvo = normalizar_rotulo(rotulo)
    opcoes = [
        opcao
        for campo in driver.find_elements(By.CSS_SELECTOR, "app-unidade-modulo select")
        if campo.is_displayed() and campo.is_enabled()
        for opcao in Select(campo).options
        if opcao.is_enabled() and normalizar_rotulo(opcao.text) == alvo
    ]
    return opcoes[0] if len(opcoes) == 1 else None


def _selecionar_opcao(driver, rotulo):
    opcao = _opcao_portal(driver, rotulo)
    if opcao is None:
        return False
    if opcao.is_selected():
        return True
    opcao.click()
    return False


def localizar_aba(driver, localizador):
    driver.switch_to.default_content()
    abas = driver.find_elements(*localizador)
    for aba in abas:
        if aba.is_displayed():
            return aba
    frames = driver.find_elements(By.CSS_SELECTOR, "iframe#contents, iframe[name='contents']")
    for frame in frames:
        try:
            driver.switch_to.frame(frame)
            for aba in driver.find_elements(*localizador):
                if aba.is_displayed():
                    return aba
        except NoSuchFrameException:
            pass
        driver.switch_to.default_content()
    return None


def ativar_aba(aba):
    if aba is None:
        return False
    if aba.get_attribute("aria-selected") == "true":
        return True
    if aba.get_attribute("aria-disabled") != "true":
        aba.click()
    return False


def contexto_unidade_ativo(driver, unidade):
    driver.switch_to.default_content()
    try:
        if not _origem(urlsplit(driver.current_url), HOST_PORTAL):
            return False
        for rotulo in (unidade, MODULO_BO):
            opcao = _opcao_portal(driver, rotulo)
            if opcao is None or not opcao.is_selected():
                return False
        return True
    except StaleElementReferenceException:
        return False


def contexto_despachos_ativo(driver, unidade, localizador):
    if not contexto_unidade_ativo(driver, unidade):
        return False
    try:
        aba = localizar_aba(driver, localizador)
        return aba is not None and aba.get_attribute("aria-selected") == "true"
    except StaleElementReferenceException:
        return False


def registros_desta_unidade_ativos(driver, unidade):
    return contexto_despachos_ativo(driver, unidade, ABA_REGISTROS)


def filtro_recebidos_ativo(driver):
    return any(campo.is_selected() for campo in driver.find_elements(*FILTRO_RECEBIDOS))


def selecionar_filtro_recebidos(driver):
    if filtro_recebidos_ativo(driver):
        return True
    if any(campo.is_enabled() for campo in driver.find_elements(*FILTRO_RECEBIDOS)):
        for rotulo in driver.find_elements(By.CSS_SELECTOR, "label[for='entradaRecebidosOutraUnidade']"):
            if rotulo.is_displayed():
                rotulo.click()
                break
    return False


def navegacao_despachos(unidade, localizador, selecionar_filtro=None):
    """Cria a navegação de uma rodada, iniciada quando o portal autenticado estiver disponível."""
    menu_aberto = False
    administracao_aberta = False

    def navegar(driver):
        nonlocal menu_aberto, administracao_aberta
        driver.switch_to.default_content()
        try:
            if not _selecionar_opcao(driver, unidade) or not _selecionar_opcao(driver, MODULO_BO):
                return False
            aba = localizar_aba(driver, localizador)
            if aba is not None:
                return ativar_aba(aba) and (selecionar_filtro is None or selecionar_filtro(driver))
            if administracao_aberta:
                return False

            itens = driver.find_elements(By.CSS_SELECTOR, "aside app-menu .nav-link")
            for item in itens:
                if item.is_displayed() and normalizar_rotulo(item.text) == "adm. despachos":
                    item.click()
                    administracao_aberta = True
                    return False
            if not menu_aberto and driver.find_elements(By.CSS_SELECTOR, "main > aside:not(.expanded)"):
                botoes = driver.find_elements(By.CSS_SELECTOR, "header .container-fluid > div > button.btn.btn-link")
                if len(botoes) == 1 and botoes[0].is_displayed() and botoes[0].is_enabled():
                    botoes[0].click()
                    menu_aberto = True
        except (ElementClickInterceptedException, ElementNotInteractableException, StaleElementReferenceException):
            pass
        return False

    return navegar


def navegacao_registros_desta_unidade(unidade):
    return navegacao_despachos(unidade, ABA_REGISTROS)


def confirmar_fila(driver, rotulo, operacao, fila_visivel):
    """A confirmação só libera a operação quando a fila está visível no domínio do SISP."""
    print(f"Conclua o login no Chrome e abra {rotulo}.")
    while True:
        try:
            input(f"Quando a fila estiver visível, aperte Enter aqui para {operacao}. Ctrl+C cancela. ")
            if _procurar_janela(driver, lambda d, u: _origem(u, HOST_PORTAL) and fila_visivel(d)):
                return True
        except (EOFError, KeyboardInterrupt):
            print("\nOperação cancelada.")
            return False
        except WebDriverException:
            print("A janela do Chrome ficou indisponível. Abra uma nova rodada pelo Despachador.")
            return False
        print(f"A fila ainda não está visível. Termine o login ou abra {rotulo} e confirme novamente.")


def aguardar_fila_automatica(driver, fila_identificada, *, navegar=None, timeout=300):
    def verificar_fila(navegador, url):
        return (_origem(url, HOST_PORTAL) and url.path.rstrip("/") != "/portal/login"
                and (navegar is None or navegar(navegador)) and fila_identificada(navegador))

    WebDriverWait(driver, timeout, poll_frequency=2).until(_monitorar_acesso(verificar_fila))


def aguardar_fila_coleta(driver, rotulo, fila_identificada, fila_visivel, *, navegar=None):
    """Retoma a coleta ao reconhecer a fila no portal."""
    if navegar is None:
        print(f"Conclua o login no Chrome e abra {rotulo}. A coleta começa ao localizar a fila. Ctrl+C cancela.")
    else:
        print(f"Conclua o login no Chrome. O Despachador abrirá {rotulo}. Ctrl+C cancela.")

    try:
        aguardar_fila_automatica(driver, fila_identificada, navegar=navegar)
    except TimeoutException:
        print(f"A fila não foi reconhecida em cinco minutos. Abra {rotulo} no SISP e confirme no terminal.")
        return confirmar_fila(driver, rotulo, "iniciar a coleta dos BOs", fila_visivel)
    except KeyboardInterrupt:
        print("\nOperação cancelada.")
        return False
    except WebDriverException:
        print("A janela do Chrome ficou indisponível. Abra uma nova rodada pelo Despachador.")
        return False
    print("Fila localizada. Iniciando a coleta dos BOs.")
    return True
