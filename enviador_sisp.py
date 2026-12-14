"""Remete os despachos aprovados quando a fila escolhida está visível após o login."""
import os
import time
import sqlite3
from contextlib import closing
from typing import Optional, List, Tuple, Dict

from dotenv import load_dotenv
from banco import PRONTO_PARA_REMESSA
from filas_sisp import aba_fila_ativa, encontrar_pendentes, painel_da_aba
from login_sisp import (ABA_ENCAMINHAMENTOS, ABA_REGISTROS, abrir_login_sisp, aguardar_fila_automatica,
                        contexto_unidade_ativo, filtro_recebidos_ativo, navegacao_despachos,
                        selecionar_filtro_recebidos)
from navegador_sisp import aguardar_fechamento_do_sisp, navegador_sisp
from rotulos_sisp import FILAS_REMESSA
load_dotenv()

# Bibliotecas externas (Selenium)
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.action_chains import ActionChains

# ==============================================================================
# CONFIGURAÇÕES
# ==============================================================================
# Caminhos absolutos para funcionar em qualquer pasta
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("BOS_DB_PATH", os.path.join(BASE_DIR, "bos.db"))

# Timeouts (ajuste fino)
WAIT_CURTO = 6
WAIT_PADRAO = 15
WAIT_LONGO = 25

# ==============================================================================
# 1. FUNÇÕES DE BANCO DE DADOS
# ==============================================================================

def get_connection() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH)


def buscar_bos_para_envio() -> List[dict]:
    """Busca BOs prontos para enviar e que tenham um despacho aprovado."""
    conn = get_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cur.execute(f"SELECT * FROM bos WHERE {PRONTO_PARA_REMESSA}")
    rows = cur.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def atualizar_status_bo(bo_id: int, revisao: int, status: str, erro: str = None) -> None:
    with closing(get_connection()) as conn, conn:
        conn.execute("""
            UPDATE bos SET status_envio_sisp=?, erro_envio=?, revisao=revisao+1
            WHERE id=? AND status_envio_sisp='EM_ENVIO' AND revisao=?
        """, (status, erro, bo_id, revisao))


def reservar(bo: dict) -> bool:
    with closing(get_connection()) as conn, conn:
        cursor = conn.execute("""
            UPDATE bos SET status_envio_sisp='EM_ENVIO', erro_envio=NULL, revisao=revisao+1
            WHERE id=? AND revisao=? AND status_envio_sisp='PRONTO_PARA_ENVIAR'
        """, (bo["id"], bo["revisao"]))
        return cursor.rowcount == 1


# ==============================================================================
# 3. HELPERS (FRAMES / CLIQUE / BUSCA)
# ==============================================================================

def _click_seguro(driver: webdriver.Chrome, elemento) -> bool:
    """Clique robusto com scroll + fallback JS."""
    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", elemento)
        time.sleep(0.20)
        elemento.click()
        return True
    except (ElementClickInterceptedException, WebDriverException):
        try:
            driver.execute_script("arguments[0].click();", elemento)
            return True
        except Exception:
            return False
    except Exception:
        try:
            driver.execute_script("arguments[0].click();", elemento)
            return True
        except Exception:
            return False


def _iter_frame_paths(driver: webdriver.Chrome, max_depth: int = 2) -> List[List[int]]:
    """Gera caminhos de frames por índice (até max_depth)."""
    paths: List[List[int]] = [[]]

    def _rec(cur_path: List[int], depth: int) -> None:
        if depth >= max_depth:
            return
        driver.switch_to.default_content()
        # aplica caminho atual
        for idx in cur_path:
            frames = driver.find_elements(By.TAG_NAME, "iframe")
            if idx >= len(frames):
                return
            driver.switch_to.frame(frames[idx])

        frames_here = driver.find_elements(By.TAG_NAME, "iframe")
        for i in range(len(frames_here)):
            new_path = cur_path + [i]
            paths.append(new_path)
            _rec(new_path, depth + 1)

    _rec([], 0)

    # remove duplicatas preservando ordem
    uniq: List[List[int]] = []
    seen = set()
    for p in paths:
        t = tuple(p)
        if t not in seen:
            seen.add(t)
            uniq.append(p)
    return uniq


def _switch_to_path(driver: webdriver.Chrome, path: List[int]) -> bool:
    """Troca para um caminho de frames (por índice)."""
    try:
        driver.switch_to.default_content()
        for idx in path:
            frames = driver.find_elements(By.TAG_NAME, "iframe")
            if idx >= len(frames):
                return False
            driver.switch_to.frame(frames[idx])
        return True
    except Exception:
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        return False


def _find_anywhere(
    driver: webdriver.Chrome,
    locator: Tuple[str, str],
    timeout: int = WAIT_PADRAO,
    must_be_displayed: bool = True,
    max_depth: int = 3,
) -> Tuple[Optional[object], Optional[List[int]]]:
    """Procura um elemento em default_content e em todos os iframes (até max_depth)."""
    end = time.time() + timeout
    paths = _iter_frame_paths(driver, max_depth=max_depth)

    while time.time() < end:
        # 1) tenta no default content
        try:
            driver.switch_to.default_content()
            els = driver.find_elements(locator[0], locator[1])
            if els:
                el = els[0]
                if (not must_be_displayed) or el.is_displayed():
                    return el, []
        except Exception:
            pass

        # 2) tenta em cada frame
        for p in paths:
            if not _switch_to_path(driver, p):
                continue
            try:
                els = driver.find_elements(locator[0], locator[1])
                if not els:
                    continue
                for el in els:
                    if (not must_be_displayed) or el.is_displayed():
                        return el, p
            except Exception:
                continue

        time.sleep(0.25)

    driver.switch_to.default_content()
    return None, None


def _click_anywhere(
    driver: webdriver.Chrome,
    locator: Tuple[str, str],
    timeout: int = WAIT_PADRAO,
    must_be_displayed: bool = True,
    max_depth: int = 3,
) -> bool:
    el, path = _find_anywhere(driver, locator, timeout=timeout, must_be_displayed=must_be_displayed, max_depth=max_depth)
    if not el:
        return False
    if path is not None:
        _switch_to_path(driver, path)
    return _click_seguro(driver, el)


def _wait_modal_open(driver: webdriver.Chrome, timeout: int = WAIT_PADRAO) -> bool:
    """
    Detecta abertura REAL do modal de destinatários.
    Não usa "table.tabela-padrao" sozinho porque isso existe na fila de BOs.
    """
    anchors = [
        # Texto típico do modal
        (By.XPATH, "//*[contains(normalize-space(.),'Usuários da unidade') or contains(normalize-space(.),'Usuarios da unidade')]"),
        # Containers de modal mais comuns (ng-bootstrap / bootstrap / overlays)
        (By.CSS_SELECTOR, "ngb-modal-window, .modal.show, .modal-dialog, .cdk-overlay-pane, .ui-dialog"),
    ]

    end = time.time() + timeout
    while time.time() < end:
        for loc in anchors:
            el, _ = _find_anywhere(driver, loc, timeout=1, must_be_displayed=True, max_depth=3)
            if el:
                return True
        time.sleep(0.25)
    return False


def _wait_modal_close(driver: webdriver.Chrome, timeout: int = WAIT_PADRAO) -> bool:
    """
    Confirma fechamento REAL do modal/overlay (destinatários etc.).
    Não usa tabela genérica como sinal de modal.
    """
    modal_markers = [
        (By.XPATH, "//*[contains(normalize-space(.),'Usuários da unidade') or contains(normalize-space(.),'Usuarios da unidade')]"),
        (By.CSS_SELECTOR, "ngb-modal-window, .modal.show, .modal-backdrop.show, .cdk-overlay-backdrop, .ui-widget-overlay, .ui-dialog"),
    ]

    end = time.time() + timeout
    while time.time() < end:
        # Se nenhum marcador estiver visível, consideramos fechado
        any_visible = False
        for loc in modal_markers:
            el, _ = _find_anywhere(driver, loc, timeout=1, must_be_displayed=True, max_depth=3)
            if el:
                any_visible = True
                break

        if not any_visible:
            return True

        time.sleep(0.25)

    return False

def _clicar_fora_para_fechar_modal(driver: webdriver.Chrome) -> None:
    """
    No SISP, o modal geralmente fecha com clique fora.
    Estratégia:
    1) clicar no backdrop/overlay (preferencial)
    2) clique JS em um ponto fora do modal-dialog
    3) fallback: ESC
    """
    # 1) tenta clicar no backdrop/overlay mais comum
    backdrop_selectors = [
        ".modal-backdrop.show",
        "ngb-modal-backdrop",
        ".cdk-overlay-backdrop",
        ".ui-widget-overlay",
    ]
    try:
        driver.switch_to.default_content()
    except Exception:
        pass

    for sel in backdrop_selectors:
        try:
            els = driver.find_elements(By.CSS_SELECTOR, sel)
            for el in els:
                try:
                    if el.is_displayed():
                        try:
                            driver.execute_script("arguments[0].click();", el)
                        except Exception:
                            _click_seguro(driver, el)
                        time.sleep(0.25)
                        return
                except Exception:
                    continue
        except Exception:
            continue

    # 2) tenta clicar em um ponto garantidamente fora do modal-dialog (se existir)
    try:
        driver.switch_to.default_content()
        dlg = driver.find_element(By.CSS_SELECTOR, ".modal-dialog")
        driver.execute_script(
            """
            const dlg = arguments[0];
            const r = dlg.getBoundingClientRect();
            function clickAt(x,y){
                const el = document.elementFromPoint(x,y);
                if (el) el.click();
            }
            // tenta topo esquerdo; se ficar “dentro” do modal, tenta um ponto antes do retângulo
            if (r.left > 30 && r.top > 30) {
                clickAt(10,10);
            } else {
                const x = Math.max(5, r.left - 10);
                const y = Math.max(5, r.top - 10);
                clickAt(x,y);
            }
            """,
            dlg,
        )
        time.sleep(0.25)
        return
    except Exception:
        pass

    # 3) fallback: ESC
    try:
        driver.switch_to.default_content()
        ActionChains(driver).send_keys(Keys.ESCAPE).perform()
        time.sleep(0.25)
    except Exception:
        pass

def _destinatario_aparece_no_form(driver: webdriver.Chrome, nome_destinatario: str) -> bool:
    """
    Verifica se o destinatário realmente foi incluído no FORM do
    'Encaminhamento Interno / Outros Despachos' (não no modal).
    Heurística: procurar o nome dentro do card desse encaminhamento.
    """
    nome_norm = " ".join((nome_destinatario or "").strip().split())
    if not nome_norm:
        return False

    # Acha o título do card do encaminhamento
    h5, path = _find_anywhere(
        driver,
        (By.XPATH, "//h5[contains(normalize-space(.),'Encaminhamento Interno / Outros Despachos')]"),
        timeout=2,
        must_be_displayed=True,
        max_depth=3,
    )
    if not h5:
        return False

    if path is not None:
        _switch_to_path(driver, path)

    try:
        try:
            container = h5.find_element(By.XPATH, "ancestor::*[contains(@class,'card')][1]")
        except Exception:
            container = h5.find_element(By.XPATH, "ancestor::div[1]")

        # 1) match exato
        els = container.find_elements(By.XPATH, f".//*[normalize-space(.)='{nome_norm}']")
        for el in els:
            try:
                if el.is_displayed():
                    return True
            except Exception:
                continue

        # 2) contains case-insensitive
        low = nome_norm.lower()
        els = container.find_elements(
            By.XPATH,
            ".//*[contains(translate(normalize-space(.),"
            " 'ABCDEFGHIJKLMNOPQRSTUVWXYZÁÀÂÃÉÊÍÓÔÕÚÇ',"
            " 'abcdefghijklmnopqrstuvwxyzáàâãéêíóôõúç'),"
            f" '{low}')]"
        )
        for el in els:
            try:
                if el.is_displayed():
                    return True
            except Exception:
                continue

    except Exception:
        return False

    return False


def _aguardar_destinatario_no_form(driver: webdriver.Chrome, nome_destinatario: str, timeout: int = 6) -> bool:
    """
    Espera alguns segundos o DOM atualizar e o nome aparecer no form.
    """
    end = time.time() + timeout
    while time.time() < end:
        if _destinatario_aparece_no_form(driver, nome_destinatario):
            return True
        time.sleep(0.25)
    return False


def _forcar_fechar_modais(driver: webdriver.Chrome, timeout: int = 8) -> bool:
    """
    Fecha qualquer modal/overlay que esteja atrapalhando (especialmente o de destinatários).
    Tenta ESC, botões Fechar/Cancelar/X, clique no backdrop e clique fora.
    Retorna True se, ao final, não houver mais modal visível.
    """
    modal_markers = [
        (By.XPATH, "//*[contains(normalize-space(.),'Usuários da unidade') or contains(normalize-space(.),'Usuarios da unidade')]"),
        (By.CSS_SELECTOR, "ngb-modal-window, .modal.show, .modal-backdrop.show, .cdk-overlay-backdrop, .ui-widget-overlay, .ui-dialog"),
    ]

    close_buttons = [
        (By.XPATH, "//button[contains(normalize-space(.),'Fechar') or contains(normalize-space(.),'Cancelar')]"),
        (By.XPATH, "//*[self::button or self::a][contains(@class,'close') or contains(@aria-label,'Close') or contains(@title,'Fechar')]"),
        (By.XPATH, "//button[.//*[contains(@class,'fa-times') or contains(@class,'fa-close')]]"),
    ]

    backdrops = [
        (By.CSS_SELECTOR, ".modal-backdrop, .cdk-overlay-backdrop, .ui-widget-overlay"),
    ]

    end = time.time() + timeout
    while time.time() < end:
        # 1) Se já não tem modal visível, sai
        any_modal = False
        for loc in modal_markers:
            el, _ = _find_anywhere(driver, loc, timeout=1, must_be_displayed=True, max_depth=3)
            if el:
                any_modal = True
                break
        if not any_modal:
            return True

        # 2) Tenta ESC
        try:
            driver.switch_to.default_content()
            ActionChains(driver).send_keys(Keys.ESCAPE).perform()
        except Exception:
            try:
                driver.switch_to.default_content()
                driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            except Exception:
                pass
        time.sleep(0.25)

        # 3) Clique fora (no SISP isso costuma fechar)
        _clicar_fora_para_fechar_modal(driver)

        # 4) Tenta clicar em botões de fechar
        for loc in close_buttons:
            el, path = _find_anywhere(driver, loc, timeout=1, must_be_displayed=True, max_depth=3)
            if el:
                if path is not None:
                    _switch_to_path(driver, path)
                _click_seguro(driver, el)
                time.sleep(0.25)

        # 5) Tenta clicar no backdrop
        for loc in backdrops:
            el, path = _find_anywhere(driver, loc, timeout=1, must_be_displayed=True, max_depth=3)
            if el:
                try:
                    if path is not None:
                        _switch_to_path(driver, path)
                    driver.execute_script("arguments[0].click();", el)
                except Exception:
                    _click_seguro(driver, el)
                time.sleep(0.25)

        # 6) Reavalia
        if _wait_modal_close(driver, timeout=2):
            return True

    return _wait_modal_close(driver, timeout=1)

def _tela_fila_pendentes(driver: webdriver.Chrome) -> bool:
    """
    Confirma que estamos na tela da FILA (onde existe o filtro 'Filtrar despachos...').
    """
    el, _ = _find_anywhere(
        driver,
        (By.CSS_SELECTOR, "input[placeholder='Filtrar despachos...']"),
        timeout=2,
        must_be_displayed=True,
        max_depth=3,
    )
    if el:
        return True

    # fallback extra: presença do componente Pendentes
    el, _ = _find_anywhere(
        driver,
        (By.XPATH, "//boin-listagem-tramitacoes[@titulo='Pendentes']"),
        timeout=2,
        must_be_displayed=True,
        max_depth=3,
    )
    return bool(el)


def _aguardar_tela_fila(driver: webdriver.Chrome, timeout: int = WAIT_PADRAO) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if _tela_fila_pendentes(driver):
            return True
        time.sleep(0.25)
    return False


def _tela_detalhe_bo(driver: webdriver.Chrome) -> bool:
    """
    Confirma que estamos na tela do BO (onde existe o card 'Encaminhamento Interno / Outros Despachos' e/ou o botão Incluir).
    """
    # Âncora mais confiável: o H5 do card
    el, _ = _find_anywhere(
        driver,
        (By.XPATH, "//h5[contains(normalize-space(.),'Encaminhamento Interno / Outros Despachos')]"),
        timeout=2,
        must_be_displayed=True,
        max_depth=3,
    )
    if el:
        return True

    # fallback: botão Incluir do encaminhamento
    el, _ = _find_anywhere(
        driver,
        (By.ID, "btAddEncaminhamento"),
        timeout=2,
        must_be_displayed=True,
        max_depth=3,
    )
    return bool(el)


def _aguardar_tela_detalhe_bo(driver: webdriver.Chrome, timeout: int = WAIT_PADRAO) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if _tela_detalhe_bo(driver):
            return True
        time.sleep(0.25)
    return False


def _aguardar_form_encaminhamento_aberto(driver: webdriver.Chrome, timeout: int = WAIT_PADRAO) -> bool:
    """
    Confirma que o form de encaminhamento está aberto (botão destinatário e/ou campo de texto).
    Reusa sua lógica atual.
    """
    end = time.time() + timeout
    while time.time() < end:
        if aguardar_form_encaminhamento(driver):
            return True
        time.sleep(0.25)
    return False


def _aguardar_modal_destinatarios(driver: webdriver.Chrome, timeout: int = WAIT_PADRAO) -> bool:
    """
    Confirma que o modal de destinatários está aberto (ngb-modal-window).
    """
    end = time.time() + timeout
    while time.time() < end:
        el, _ = _find_anywhere(
            driver,
            (By.CSS_SELECTOR, "ngb-modal-window"),
            timeout=1,
            must_be_displayed=True,
            max_depth=3,
        )
        if el:
            return True
        time.sleep(0.25)
    return False

# ==============================================================================
# 4. FUNÇÕES DE NAVEGAÇÃO (BO -> FORM -> DESTINATÁRIO -> TEXTO -> SALVAR)
# ==============================================================================

def controles_pesquisa_fila(driver, localizador, filtro):
    try:
        aba = aba_fila_ativa(driver, localizador, filtro)
        if aba is None:
            return None
        painel = painel_da_aba(driver, aba)
        escopos = (painel, driver) if painel is not None else (driver,)
        for escopo in escopos:
            campos = [c for c in escopo.find_elements(By.CSS_SELECTOR, "input[placeholder^='Filtrar despachos']")
                      if c.is_displayed() and c.is_enabled()]
            if len(campos) != 1:
                continue
            campo = campos[0]
            grupos = campo.find_elements(By.XPATH,
                "./ancestor::div[contains(concat(' ', normalize-space(@class), ' '), ' input-group ')][1]")
            for bloco in (*grupos, escopo):
                botoes = [b for b in bloco.find_elements(By.XPATH, ".//button[normalize-space(.)='Pesquisar']")
                          if b.is_displayed()]
                if len(botoes) == 1:
                    return campo, botoes[0]
    except StaleElementReferenceException:
        pass
    return None


def encontrar_bo_na_lista(driver, numero_bo, unidade, aba, filtro, coluna_numero):
    """Pesquisa dentro da aba esperada e devolve a célula de um único BO pendente."""
    numero_exato = "".join((numero_bo or "").split())
    if not numero_exato:
        return None
    if not contexto_unidade_ativo(driver, unidade):
        raise RuntimeError("A unidade selecionada no SISP mudou.")
    controles = controles_pesquisa_fila(driver, aba, filtro)
    if controles is None:
        raise RuntimeError("Não encontrei a pesquisa na aba ativa.")

    print(f"Pesquisando o número completo do BO {numero_exato}.")
    campo, botao = controles
    campo.send_keys(Keys.CONTROL, "a")
    campo.send_keys(Keys.BACKSPACE)
    campo.send_keys(numero_exato)
    WebDriverWait(driver, WAIT_CURTO).until(lambda _: botao.is_displayed() and botao.is_enabled())
    if not _click_seguro(driver, botao):
        raise RuntimeError("Não consegui pesquisar na fila selecionada.")

    def localizar(d):
        if not contexto_unidade_ativo(d, unidade):
            raise RuntimeError("A unidade selecionada no SISP mudou durante a pesquisa.")
        _, _, linhas = encontrar_pendentes(d, aba, filtro)
        celulas = []
        for linha in linhas:
            colunas = linha.find_elements(By.TAG_NAME, "td")
            if len(colunas) > coluna_numero:
                celula = colunas[coluna_numero]
                if "".join(celula.text.split()) == numero_exato:
                    celulas.append(celula)
        if len(celulas) > 1:
            raise RuntimeError(f"O BO {numero_bo} aparece mais de uma vez nos pendentes. Confira no SISP.")
        return celulas[0] if celulas else False

    try:
        return WebDriverWait(driver, WAIT_LONGO, ignored_exceptions=(StaleElementReferenceException,)).until(localizar)
    except TimeoutException:
        return None


def clicar_botao_incluir_interno(driver: webdriver.Chrome) -> bool:
    """Clica no botão Incluir da seção 'Encaminhamento Interno / Outros Despachos'."""
    print("   🔎 Abrindo formulário: Encaminhamento Interno / Outros Despachos...")

    # ✅ HTML que você mandou:
    # <h5 class="card-title"> Encaminhamento Interno / Outros Despachos
    #   <button id="btAddEncaminhamento" ...> ... Incluir</button>
    #
    # Como IDs podem se repetir, a âncora é o H5 do título.
    xpath_correto = (
        "//h5[contains(normalize-space(.),'Encaminhamento Interno / Outros Despachos')]"
        "//button[@id='btAddEncaminhamento' and contains(normalize-space(.),'Incluir')]"
    )

    if _click_anywhere(driver, (By.XPATH, xpath_correto), timeout=WAIT_PADRAO, must_be_displayed=True, max_depth=3):
        time.sleep(1.0)
        return True

    # fallback: ainda tenta por id, mas escolhendo o que estiver mais perto do título
    # (último recurso)
    el_titulo, _ = _find_anywhere(
        driver,
        (By.XPATH, "//h5[contains(normalize-space(.),'Encaminhamento Interno / Outros Despachos')]"),
        timeout=WAIT_PADRAO,
        must_be_displayed=True,
        max_depth=3,
    )
    if el_titulo:
        try:
            btn = el_titulo.find_element(By.XPATH, ".//button[@id='btAddEncaminhamento']")
            if _click_seguro(driver, btn):
                time.sleep(1.0)
                return True
        except Exception:
            pass

    return False


def aguardar_form_encaminhamento(driver: webdriver.Chrome) -> bool:
    """Confirma que o formulário abriu (botão destinatário ou campo de texto)."""
    el, _ = _find_anywhere(driver, (By.ID, "btAddDestinatario"), timeout=WAIT_PADRAO, must_be_displayed=True, max_depth=3)
    if el:
        return True

    el, _ = _find_anywhere(
        driver,
        (By.XPATH, "//button[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZÁÀÂÃÉÊÍÓÔÕÚÇ', 'abcdefghijklmnopqrstuvwxyzáàâãéêíóôõúç'), 'incluir destinat')]"),
        timeout=WAIT_PADRAO,
        must_be_displayed=True,
        max_depth=3,
    )
    if el:
        return True

    el, _ = _find_anywhere(driver, (By.TAG_NAME, "textarea"), timeout=WAIT_CURTO, must_be_displayed=True, max_depth=3)
    if el:
        return True

    el, _ = _find_anywhere(driver, (By.XPATH, "//*[@contenteditable='true']"), timeout=WAIT_CURTO, must_be_displayed=True, max_depth=3)
    if el:
        return True

    return False


def selecionar_destinatario(driver: webdriver.Chrome, nome_destinatario: str) -> bool:
    """
    Seleciona destinatário garantindo que ele foi REALMENTE incluído no formulário.

    Estratégia (5 tentativas):
    - abre modal
    - clica no botão azul da linha do nome (ngbtooltip="Selecionar usuário" / ícone fa-user-plus)
    - fecha modal (clique fora/backdrop)
    - CONFERE se o nome apareceu no formulário
    - se não apareceu, tenta de novo
    """
    nome_norm = " ".join((nome_destinatario or "").strip().split())
    print(f"   👤 Selecionando destinatário: {nome_norm}")

    if not nome_norm:
        print("   ℹ️ Nome de destinatário vazio. Nada a selecionar.")
        return True

    if not aguardar_form_encaminhamento(driver):
        print("   ❌ Formulário não parece estar aberto.")
        return False

    # Se por algum motivo já estiver incluído, não mexe
    if _aguardar_destinatario_no_form(driver, nome_norm, timeout=1):
        print("   ✅ Destinatário já aparece no formulário. Seguindo.")
        return True

    MAX_TENTATIVAS = 5

    # XPath do BOTÃO AZUL da linha do nome (bem determinístico, baseado no seu HTML)
    btn_xpath_exato = (
        f"//ngb-modal-window"
        f"//a[contains(@class,'link') and normalize-space(.)='{nome_norm}']"
        f"/ancestor::tr[1]"
        f"//button[@ngbtooltip='Selecionar usuário' or @ngbtooltip='Selecionar usuario' or .//i[contains(@class,'fa-user-plus')]]"
    )

    # fallback case-insensitive
    low = nome_norm.lower()
    btn_xpath_ci = (
        f"//ngb-modal-window"
        f"//a[contains(@class,'link') and contains("
        f"translate(normalize-space(.),"
        f"'ABCDEFGHIJKLMNOPQRSTUVWXYZÁÀÂÃÉÊÍÓÔÕÚÇ',"
        f"'abcdefghijklmnopqrstuvwxyzáàâãéêíóôõúç'),"
        f"'{low}')]"
        f"/ancestor::tr[1]"
        f"//button[@ngbtooltip='Selecionar usuário' or @ngbtooltip='Selecionar usuario' or .//i[contains(@class,'fa-user-plus')]]"
    )

    for tentativa in range(1, MAX_TENTATIVAS + 1):
        print(f"   🔁 Tentativa {tentativa}/{MAX_TENTATIVAS} de selecionar destinatário...")

        # garante que não tem modal velho atrapalhando
        _forcar_fechar_modais(driver, timeout=4)

        # 1) clicar no botão "Incluir destinatário"
        el_btn, path_btn = _find_anywhere(driver, (By.ID, "btAddDestinatario"), timeout=WAIT_PADRAO, must_be_displayed=True, max_depth=3)
        if el_btn:
            if path_btn is not None:
                _switch_to_path(driver, path_btn)
            if not _click_seguro(driver, el_btn):
                print("   ❌ Não consegui clicar no botão 'Incluir destinatário'.")
                continue
        else:
            ok = _click_anywhere(
                driver,
                (By.XPATH, "//button[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZÁÀÂÃÉÊÍÓÔÕÚÇ', 'abcdefghijklmnopqrstuvwxyzáàâãéêíóôõúç'), 'incluir destinat')]"),
                timeout=WAIT_PADRAO,
                must_be_displayed=True,
                max_depth=3,
            )
            if not ok:
                print("   ❌ Não consegui clicar no botão 'Incluir destinatário'.")
                continue

        print("   ✅ Botão 'Incluir destinatário' clicado. Aguardando modal...")

        if not _wait_modal_open(driver, timeout=WAIT_PADRAO):
            print("   ❌ Modal de destinatários não apareceu.")
            continue

        time.sleep(0.35)

        # 2) clicar no BOTÃO AZUL exato do nome
        btn, path = _find_anywhere(driver, (By.XPATH, btn_xpath_exato), timeout=6, must_be_displayed=True, max_depth=3)
        if not btn:
            btn, path = _find_anywhere(driver, (By.XPATH, btn_xpath_ci), timeout=4, must_be_displayed=True, max_depth=3)

        if not btn:
            print(f"   ❌ Não encontrei o botão azul (Selecionar usuário) para '{nome_norm}' no modal.")
            _forcar_fechar_modais(driver, timeout=3)
            return False  # erro determinístico: nome não está na lista / mudou estrutura

        if path is not None:
            _switch_to_path(driver, path)

        try:
            driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
            time.sleep(0.2)
        except Exception:
            pass

        if not _click_seguro(driver, btn):
            print("   ⚠️ Falha ao clicar no botão azul. Vou tentar novamente...")
            continue

        print("   ✅ Botão azul clicado.")
        time.sleep(0.35)

        # 3) Fecha modal
        _clicar_fora_para_fechar_modal(driver)
        if not _wait_modal_close(driver, timeout=3):
            _forcar_fechar_modais(driver, timeout=4)

        # 4) CONFERE se entrou no formulário
        if _aguardar_destinatario_no_form(driver, nome_norm, timeout=6):
            print("   ✅ Destinatário confirmado no formulário.")
            return True

        print("   ⚠️ Modal fechou, mas destinatário NÃO apareceu no formulário. Vou tentar novamente...")

    print(f"   ❌ Não consegui confirmar o destinatário no formulário após {MAX_TENTATIVAS} tentativas.")
    return False

def preencher_texto_despacho(driver: webdriver.Chrome, texto: str) -> bool:
    """Preenche o texto no editor do despacho, priorizando contenteditable."""

    # 1) Primeiro tenta editor rico/contenteditable, que parece ser o caso do SISP
    campo, _ = _find_anywhere(
        driver,
        (By.XPATH, "//*[@contenteditable='true']"),
        timeout=4,
        must_be_displayed=True,
        max_depth=3
    )

    if campo:
        try:
            _click_seguro(driver, campo)
            time.sleep(0.1)
            driver.execute_script("arguments[0].innerText = '';", campo)
            campo.send_keys(texto)
            print("   ✅ Texto do despacho preenchido (contenteditable).")
            return True
        except Exception:
            pass

    # 2) Fallback para textarea, se algum dia o SISP mudar o componente
    campo, _ = _find_anywhere(
        driver,
        (By.TAG_NAME, "textarea"),
        timeout=4,
        must_be_displayed=True,
        max_depth=3
    )

    if campo:
        try:
            _click_seguro(driver, campo)
            time.sleep(0.1)
            campo.clear()
            campo.send_keys(texto)
            print("   ✅ Texto do despacho preenchido (textarea).")
            return True
        except Exception:
            pass

    print("   ❌ Não encontrei campo para colar o texto (contenteditable/textarea).")
    return False

def clicar_salvar(driver: webdriver.Chrome) -> bool:
    """Clica em Salvar/Gravar e tenta confirmar."""
    locs = [
        (By.XPATH, "//button[contains(.,'Salvar') or contains(.,'Gravar')]") ,
        (By.XPATH, "//input[@type='submit' and (contains(@value,'Salvar') or contains(@value,'Gravar'))]"),
    ]

    for loc in locs:
        botao, caminho = _find_anywhere(driver, loc, timeout=WAIT_PADRAO, must_be_displayed=True, max_depth=3)
        if botao is None:
            continue
        if caminho is not None:
            _switch_to_path(driver, caminho)
        try:
            botao.click()
        except WebDriverException:
            return False
        mensagem, _ = _find_anywhere(
            driver,
            (By.XPATH, "//*[@role='alert' or @role='status' or contains(@class,'alert-success') or contains(@class,'toast-success')]"
             "[contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'sucesso') or "
             "contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'gravado') or "
             "contains(translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'salvo')]"),
            timeout=WAIT_PADRAO, must_be_displayed=True, max_depth=3)
        return mensagem is not None

    print("   ❌ Não encontrei botão Salvar/Gravar.")
    return False

def clicar_marcar_como_resolvido(driver: webdriver.Chrome) -> bool:
    """Clica no botão 'Marcar como resolvido' e aguarda voltar para a fila."""
    print("   ✅ Tentando clicar em 'Marcar como resolvido'...")

    # Prioriza exatamente o que você mostrou no HTML:
    # <button ngbtooltip="Marcar como resolvido" class="btn btn-success"> ... Marcar como resolvido </button>
    locs = [
        (By.CSS_SELECTOR, "button[ngbtooltip='Marcar como resolvido']"),
        (By.XPATH, "//button[@ngbtooltip='Marcar como resolvido']"),
        (By.XPATH, "//button[contains(normalize-space(.), 'Marcar como resolvido')]"),
    ]

    clicou = False
    for loc in locs:
        if _click_anywhere(driver, loc, timeout=WAIT_PADRAO, must_be_displayed=True, max_depth=3):
            clicou = True
            break

    if not clicou:
        print("   ❌ Não encontrei / não consegui clicar em 'Marcar como resolvido'.")
        return False

    # Ao clicar, o SISP volta automaticamente para a fila.
    # Heurística: aguarda o botão sumir (porque você saiu da tela do BO).
    end = time.time() + WAIT_LONGO
    while time.time() < end:
        el, _ = _find_anywhere(
            driver,
            (By.CSS_SELECTOR, "button[ngbtooltip='Marcar como resolvido']"),
            timeout=2,
            must_be_displayed=True,
            max_depth=3,
        )
        if not el:
            print("   ✅ Voltou para a fila (botão 'Marcar como resolvido' não está mais visível).")
            return True
        time.sleep(0.4)

    print("   ⚠️ Cliquei em 'Marcar como resolvido', mas não confirmei a volta automática para a fila.")
    return False


def processar_envio_bo(driver: webdriver.Chrome, bo_dados: Dict, celula_numero) -> None:
    numero_bo = bo_dados["numero_bo"]
    idx_aprovado = bo_dados["despacho_aprovado"]
    texto_despacho = bo_dados.get(f"despacho_{idx_aprovado}")
    destinatario_nome = bo_dados.get("destinatario")

    if not texto_despacho:
        print(f"❌ Erro: Texto do despacho {idx_aprovado} está vazio no banco.")
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Texto vazio")
        return

    print(f"\n🚀 Iniciando envio do BO {numero_bo}...")
    print(f"   📄 Destinatário alvo: {destinatario_nome}")

    try:
        clicou_bo = _click_seguro(driver, celula_numero)
        if not clicou_bo:
            clicou_bo = _click_seguro(driver, celula_numero.find_element(By.XPATH, "./.."))
    except WebDriverException:
        clicou_bo = False
    if not clicou_bo:
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Não abriu a linha do BO")
        return

    # CHECKPOINT 2: confirmar que entrou na tela de DETALHE do BO
    if not _aguardar_tela_detalhe_bo(driver, timeout=12):
        print("   ❌ Cliquei o BO, mas não confirmei a tela de detalhe (card de Encaminhamento não apareceu). Abortando.")
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Não entrou na tela de detalhe do BO")
        return

    time.sleep(4)

    clicou_incluir = clicar_botao_incluir_interno(driver)
    if not clicou_incluir:
        print("   ❌ Não consegui clicar no botão 'Incluir' do Encaminhamento Interno.")
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Falha ao clicar Incluir interno")
        return

    # CHECKPOINT 3: confirmar form aberto
    if not _aguardar_form_encaminhamento_aberto(driver, timeout=10):
        print("   ❌ Não consegui confirmar abertura do formulário.")
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Form não abriu")
        return

    # --- DESTINATÁRIO (opcional) ---
    destinatario_norm = (destinatario_nome or "").strip()

    # trata placeholders comuns como "sem destinatário"
    if destinatario_norm in {"", "-", "—", "N/A", "NA", "NÃO", "NAO", "SEM", "SEM DESTINATÁRIO", "SEM DESTINATARIO"}:
        destinatario_norm = ""

    if destinatario_norm:
        ok_dest = selecionar_destinatario(driver, destinatario_norm)
        if not ok_dest:
            print("   🛑 Abortando este BO pois o destinatário não foi selecionado.")
            atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Destinatário não selecionado")
            return
    else:
        print("   ℹ️ Sem destinatário no BD. Pulando seleção e seguindo apenas com o texto do despacho.")

    ok_texto = preencher_texto_despacho(driver, texto_despacho)
    if not ok_texto:
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Falha ao preencher texto")
        return

    # --- TRAVA FINAL: se deveria ter destinatário, não salva sem confirmar no formulário ---
    if destinatario_norm:
        if not _aguardar_destinatario_no_form(driver, destinatario_norm, timeout=3):
            print("   ❌ Destinatário era obrigatório (veio do BD), mas não está no formulário. Abortando para não salvar sem destinatário.")
            atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Destinatário não confirmado no formulário")
            return

    # CHECKPOINT 4: antes de salvar, confirmar que ainda estou no form (campo texto existe)
    if not aguardar_form_encaminhamento(driver):
        print("   ❌ Perdi o formulário antes de salvar (provável navegação/re-render). Abortando para não salvar errado.")
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ERRO", "Perdeu form antes de salvar")
        return

    # --- SALVAR ---
    if not clicar_salvar(driver):
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "CONFERIR_SISP", "Salvamento sem confirmação")
        return
    if not clicar_marcar_como_resolvido(driver) or not _aguardar_tela_fila(driver, timeout=12):
        atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "CONFERIR_SISP", "Confira a resolução do BO no SISP")
        return
    atualizar_status_bo(bo_dados["id"], bo_dados["revisao"] + 1, "ENVIADO")

    # 7) Não precisa voltar manualmente: "Marcar como resolvido" já retorna para a fila.
    print("   ✅ Pronto para o próximo BO (já está/estará na fila).")


# ==============================================================================
# 5. MAIN
# ==============================================================================

def remeter(driver: webdriver.Chrome, unidade: str, fila: str, aprovados) -> bool:
    recebidos = fila == "recebidos"
    aba = ABA_ENCAMINHAMENTOS if recebidos else ABA_REGISTROS
    filtro = filtro_recebidos_ativo if recebidos else None
    selecionar_filtro = selecionar_filtro_recebidos if recebidos else None
    coluna_numero = 1 if recebidos else 0
    rotulo = f"{FILAS_REMESSA[fila]} em {unidade}"
    navegar = navegacao_despachos(unidade, aba, selecionar_filtro)

    def fila_da_unidade(d):
        return (contexto_unidade_ativo(d, unidade)
                and controles_pesquisa_fila(d, aba, filtro) is not None
                and encontrar_pendentes(d, aba, filtro)[0] is not None)

    def restaurar_fila(d):
        return contexto_unidade_ativo(d, unidade) and navegar(d)

    print(f"Unidade com {len(aprovados)} despacho(s) aprovado(s). Abrindo {rotulo}.")
    abrir_login_sisp(driver)
    print("Aguardando a lista de Pendentes da aba selecionada. Se necessário, abra essa aba no Chrome.")
    try:
        aguardar_fila_automatica(driver, fila_da_unidade, navegar=navegar)
        print("Fila de Pendentes localizada. Iniciando a remessa.")
    except TimeoutException:
        print("A fila escolhida não ficou visível dentro do tempo de espera. Nenhum despacho foi enviado nesta rodada.")
        return True
    except WebDriverException:
        print("O Chrome do SISP ficou indisponível.")
        return False

    for bo in aprovados:
        try:
            if not fila_da_unidade(driver):
                aguardar_fila_automatica(driver, fila_da_unidade, navegar=restaurar_fila, timeout=12)
            celula = encontrar_bo_na_lista(driver, bo["numero_bo"], unidade, aba, filtro, coluna_numero)
        except RuntimeError as erro:
            print(f"Remessa interrompida. {erro}")
            return True
        except WebDriverException:
            print("Não consegui conferir a fila selecionada no Chrome. Remessa interrompida.")
            return True
        if celula is None:
            print(f"BO {bo['numero_bo']} não localizado nos pendentes desta fila. Continua aprovado.")
        elif reservar(bo):
            processar_envio_bo(driver, bo, celula)
            time.sleep(2)

    try:
        if not fila_da_unidade(driver):
            aguardar_fila_automatica(driver, fila_da_unidade, navegar=restaurar_fila, timeout=12)
        controles = controles_pesquisa_fila(driver, aba, filtro)
        if controles is not None:
            campo, botao = controles
            if campo.get_attribute("value"):
                campo.send_keys(Keys.CONTROL, "a")
                campo.send_keys(Keys.BACKSPACE)
                if botao.is_enabled():
                    _click_seguro(driver, botao)
    except WebDriverException:
        print("Não consegui reabrir a lista de Pendentes. Confira a tela do SISP.")
    print("Rodada de remessa concluída. Consulte o status dos despachos no Despachador.")
    return True


def main() -> None:
    unidade = os.getenv("SISP_UNIDADE", "").strip()
    fila = os.getenv("SISP_FILA_REMESSA", "").strip()
    if not unidade or fila not in FILAS_REMESSA:
        print("Abra o Despachador, selecione a unidade e escolha um dos botões de remessa.")
        return
    aprovados = buscar_bos_para_envio()
    if not aprovados:
        print("Nenhum despacho aprovado na unidade selecionada.")
        return
    with navegador_sisp() as driver:
        if driver is not None and remeter(driver, unidade, fila, aprovados):
            aguardar_fechamento_do_sisp(driver)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n👋 Interrompido pelo usuário.")

