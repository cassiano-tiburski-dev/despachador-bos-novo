import time
from contextlib import contextmanager
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager

from downloads import reservar_arquivo

PERFIL_SISP = Path(__file__).resolve().with_name(".chrome-sisp")


def aguardar_fechamento_do_sisp(driver):
    print("O Chrome permanecerá aberto para conferência. Feche a janela do SISP para liberar a próxima rodada.")
    try:
        while driver.window_handles:
            time.sleep(1)
    except WebDriverException:
        pass


def perfil_sisp_disponivel():
    if not PERFIL_SISP.is_dir():
        return True
    with reservar_arquivo(PERFIL_SISP / "despachador.lock") as reservado:
        return reservado


@contextmanager
def navegador_sisp(pasta_download=None):
    """Usa um perfil separado com as permissões escolhidas pelo operador."""
    PERFIL_SISP.mkdir(exist_ok=True)
    with reservar_arquivo(PERFIL_SISP / "despachador.lock") as reservado:
        if not reservado:
            print("Uma rodada já está usando o perfil do SISP. Encerre-a antes de iniciar outra.")
            yield None
            return

        opcoes = Options()
        opcoes.add_argument(f"--user-data-dir={PERFIL_SISP}")
        if pasta_download is not None:
            opcoes.add_experimental_option("prefs", {
                "download.default_directory": str(Path(pasta_download).resolve()),
                "download.prompt_for_download": False,
                "download.directory_upgrade": True,
                "plugins.always_open_pdf_externally": True,
            })
        driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=opcoes)
        try:
            driver.maximize_window()
            yield driver
        finally:
            try:
                driver.quit()
            except WebDriverException:
                print("O Chrome do SISP já foi fechado ou não respondeu ao encerramento.")
