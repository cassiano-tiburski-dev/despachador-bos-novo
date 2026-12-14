import os
import time
import sqlite3
import re
from pathlib import Path
from typing import Set, Optional, List

from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    ElementClickInterceptedException,
    StaleElementReferenceException, 
)
from PyPDF2 import PdfReader
from downloads import aguardar_pdf, pdf_ja_baixado, pdf_local, reservar_coleta, salvar_extracao_pdf
from filas_sisp import (avancar_pendentes, coletar_pagina_pendentes, coletar_paginas_pendentes,
                        encontrar_pendentes, manter_fila_aberta, voltar_aos_pendentes)
from login_sisp import (ABA_ENCAMINHAMENTOS, abrir_login_sisp, aguardar_fila_coleta, contexto_unidade_ativo,
                        filtro_recebidos_ativo, navegacao_despachos, selecionar_filtro_recebidos)
from navegador_sisp import navegador_sisp
from dotenv import load_dotenv

load_dotenv()

# ==============================================================================
# CONFIGURAÇÕES
# ==============================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("BOS_DB_PATH", os.path.join(BASE_DIR, "bos.db"))
DOWNLOAD_DIR = os.getenv("BOS_PDF_DIR", os.path.join(BASE_DIR, "pdf_bos"))

# Nome do filtro na aba Encaminhamentos
ABA_TEXTO_ALVO = "Recebidos de outra unidade"

# Opção do dropdown de impressão (texto visível)
OPCAO_IMPRESSAO_ALVO = "Imprimir registro (com imagens)"


# ==============================================================================
# BANCO
# ==============================================================================

def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db_schema() -> None:
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS bos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            numero_bo TEXT NOT NULL UNIQUE,
            data_hora TEXT,
            unidade TEXT,
            natureza TEXT,
            municipio TEXT,
            texto_resumido TEXT,
            texto_completo TEXT,
            link_pdf TEXT,
            score_gravidade INTEGER,
            score_viabilidade INTEGER,
            score_urgencia INTEGER,
            score_risco_reiteracao INTEGER,
            score_vulnerabilidade INTEGER,
            score_repercussao INTEGER,
            score_total INTEGER,
            classe_prioridade TEXT,
            despacho_1 TEXT,
            despacho_2 TEXT,
            despacho_3 TEXT,
            tipo_despacho_1 TEXT,
            tipo_despacho_2 TEXT,
            tipo_despacho_3 TEXT,
            despacho_aprovado INTEGER,
            destinatario TEXT,
            status_envio_sisp TEXT,
            decisao_bo TEXT,
            registro_relacionado TEXT,
            procedimento_policial_relacionado TEXT
        );
    """)

    cur.execute("PRAGMA table_info(bos);")
    cols = [row["name"] for row in cur.fetchall()]
    if "texto_completo" not in cols:
        cur.execute("ALTER TABLE bos ADD COLUMN texto_completo TEXT;")
    if "link_pdf" not in cols:
        cur.execute("ALTER TABLE bos ADD COLUMN link_pdf TEXT;")
    if "registro_relacionado" not in cols:
        cur.execute("ALTER TABLE bos ADD COLUMN registro_relacionado TEXT;")
    if "procedimento_policial_relacionado" not in cols:
        cur.execute("ALTER TABLE bos ADD COLUMN procedimento_policial_relacionado TEXT;")

    conn.commit()
    conn.close()


def carregar_bos_existentes() -> Set[str]:
    """
    Considera como "já processado" apenas quem realmente possui texto_completo.
    Isso evita pular BO que entrou no banco de forma incompleta.
    """
    init_db_schema()
    conn = get_connection()
    cur = conn.cursor()
    s: Set[str] = set()
    try:
        cur.execute("""
            SELECT numero_bo
            FROM bos
            WHERE numero_bo IS NOT NULL
              AND TRIM(numero_bo) <> ''
              AND texto_completo IS NOT NULL
              AND TRIM(texto_completo) <> '';
        """)
        for row in cur.fetchall():
            if row["numero_bo"]:
                s.add(row["numero_bo"])
    finally:
        conn.close()
    return s


def _extrair_prefixo_numero_bo(numero_bo: str) -> str:
    """
    Extrai o prefixo estável do BO, ex:
      '1273205/2025-BOCOP-02384.2025.0000596' -> '1273205/2025-'
    """
    s = (numero_bo or "").strip()
    m = re.match(r"^(\d+/\d{4}-)", s)
    return m.group(1) if m else ""


def _expandir_registro_relacionado(rel: str, numero_bo_base: str) -> str:
    """
    Se 'rel' vier curto (ex: 'BO-00580.2025.0001020'), completa com o prefixo do BO base.
    Se já vier completo, retorna como está.
    """
    r = (rel or "").strip()
    if not r:
        return ""

    if re.match(r"^\d+/\d{4}-", r):
        return r

    prefixo = _extrair_prefixo_numero_bo(numero_bo_base)
    if prefixo:
        return prefixo + r

    return r


def carregar_bos_relacionados_para_pular() -> Set[str]:
    """
    Preserva a lógica específica do fluxo de outras unidades:
    expande BOs relacionados "curtos" usando o prefixo do numero_bo da linha base.
    """
    init_db_schema()
    conn = get_connection()
    cur = conn.cursor()
    skip: Set[str] = set()

    try:
        cur.execute("""
            SELECT numero_bo, registro_relacionado
            FROM bos
            WHERE registro_relacionado IS NOT NULL
              AND TRIM(registro_relacionado) <> '';
        """)
        rows = cur.fetchall()

        for row in rows:
            numero_base = (row["numero_bo"] or "").strip()
            raw_rel = (row["registro_relacionado"] or "").strip()
            if not raw_rel:
                continue

            partes = [p.strip() for p in re.split(r"[;\r\n]+", raw_rel) if p.strip()]

            for p in partes:
                skip.add(p)
                exp = _expandir_registro_relacionado(p, numero_base)
                if exp:
                    skip.add(exp)

    except sqlite3.Error:
        pass
    finally:
        conn.close()

    return skip


def caminho_para_file_url(caminho: Optional[str]) -> Optional[str]:
    if not caminho:
        return None
    try:
        return Path(caminho).absolute().as_uri()
    except Exception:
        caminho_norm = caminho.replace("\\", "/")
        return f"file:///{caminho_norm}"


def bo_tem_texto_completo_salvo(numero_bo: str) -> bool:
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT texto_completo
            FROM bos
            WHERE numero_bo = ?;
        """, (numero_bo,))
        row = cur.fetchone()
        if not row:
            return False
        texto = (row["texto_completo"] or "").strip()
        return bool(texto)
    finally:
        conn.close()


def inserir_bo_no_banco(
    numero_bo: str,
    data_hora: str,
    unidade: Optional[str],
    natureza: Optional[str],
    municipio: Optional[str],
    texto_pdf: str,
    caminho_pdf: str
) -> bool:
    """
    Insere ou atualiza o BO, e só retorna True se confirmar que texto_completo
    ficou salvo no banco.
    """
    conn = get_connection()
    cur = conn.cursor()

    numero_bo = (numero_bo or "").strip()
    data_hora = (data_hora or "").strip()
    unidade = (unidade or "").strip() or None
    natureza = (natureza or "").strip() or None
    municipio = (municipio or "").strip() or None
    texto_pdf = (texto_pdf or "").strip()
    link_pdf = caminho_para_file_url(caminho_pdf) if caminho_pdf else None

    try:
        cur.execute("""
            SELECT id, texto_completo, link_pdf, unidade, natureza, municipio, data_hora
            FROM bos
            WHERE numero_bo = ?;
        """, (numero_bo,))
        row = cur.fetchone()

        if row is None:
            cur.execute("""
                INSERT INTO bos (
                    numero_bo, data_hora, unidade, natureza, municipio,
                    texto_resumido, texto_completo, link_pdf, status_envio_sisp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """, (
                numero_bo,
                data_hora,
                unidade,
                natureza,
                municipio,
                "",
                texto_pdf,
                link_pdf,
                "PENDENTE"
            ))
            print(f"   💾 BO inserido no banco: {numero_bo} | chars texto = {len(texto_pdf)}")

        else:
            texto_atual = (row["texto_completo"] or "").strip()
            link_atual = (row["link_pdf"] or "").strip()
            unidade_atual = (row["unidade"] or "").strip()
            natureza_atual = (row["natureza"] or "").strip()
            municipio_atual = (row["municipio"] or "").strip()
            data_hora_atual = (row["data_hora"] or "").strip()

            atualizar_texto = (not texto_atual and bool(texto_pdf)) or (len(texto_pdf) > len(texto_atual))
            atualizar_link = bool(link_pdf) and not pdf_local(link_atual)
            atualizar_unidade = (not unidade_atual and bool(unidade))
            atualizar_natureza = (not natureza_atual and bool(natureza))
            atualizar_municipio = (not municipio_atual and bool(municipio))
            atualizar_data_hora = (not data_hora_atual and bool(data_hora))

            if (
                atualizar_texto
                or atualizar_link
                or atualizar_unidade
                or atualizar_natureza
                or atualizar_municipio
                or atualizar_data_hora
            ):
                cur.execute("""
                    UPDATE bos
                    SET
                        data_hora = CASE
                            WHEN (data_hora IS NULL OR TRIM(data_hora) = '') AND ? <> '' THEN ?
                            ELSE data_hora
                        END,
                        unidade = CASE
                            WHEN (unidade IS NULL OR TRIM(unidade) = '') AND ? <> '' THEN ?
                            ELSE unidade
                        END,
                        natureza = CASE
                            WHEN (natureza IS NULL OR TRIM(natureza) = '') AND ? <> '' THEN ?
                            ELSE natureza
                        END,
                        municipio = CASE
                            WHEN (municipio IS NULL OR TRIM(municipio) = '') AND ? <> '' THEN ?
                            ELSE municipio
                        END,
                        texto_completo = CASE
                            WHEN (texto_completo IS NULL OR TRIM(texto_completo) = '') AND ? <> '' THEN ?
                            WHEN LENGTH(COALESCE(?, '')) > LENGTH(COALESCE(texto_completo, '')) THEN ?
                            ELSE texto_completo
                        END,
                        link_pdf = CASE
                            WHEN ? THEN ?
                            ELSE link_pdf
                        END
                    WHERE numero_bo = ?;
                """, (
                    data_hora, data_hora,
                    unidade or "", unidade or "",
                    natureza or "", natureza or "",
                    municipio or "", municipio or "",
                    texto_pdf, texto_pdf,
                    texto_pdf, texto_pdf,
                    atualizar_link, link_pdf,
                    numero_bo
                ))
                print(f"   🔄 BO atualizado no banco: {numero_bo} | chars texto = {len(texto_pdf)}")
            else:
                print(f"   ℹ️ BO já existia e não precisou atualizar: {numero_bo}")

        conn.commit()

        if bo_tem_texto_completo_salvo(numero_bo):
            print(f"   ✅ Confirmação: texto_completo salvo no banco para {numero_bo}.")
            return True

        print(f"   ❌ Falha: BO {numero_bo} ficou sem texto_completo no banco.")
        return False

    finally:
        conn.close()


# ==============================================================================
# HELPERS SELENIUM
# ==============================================================================

def clicar_seguro(driver, elemento, descricao="elemento") -> bool:
    try:
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", elemento)
        time.sleep(0.3)
        elemento.click()
        print(f"   ✅ Cliquei em {descricao}.")
        return True
    except (ElementClickInterceptedException, StaleElementReferenceException):
        try:
            driver.execute_script("arguments[0].click();", elemento)
            print(f"   ✅ Cliquei em {descricao} via JS.")
            return True
        except Exception as e:
            print(f"   ❌ Falha ao clicar em {descricao} via JS: {e}")
            return False
    except Exception as e:
        print(f"   ❌ Erro ao clicar em {descricao}: {e}")
        return False


def entrar_no_iframe_conteudo(driver, espera=5) -> None:
    driver.switch_to.default_content()
    if driver.find_elements(*ABA_ENCAMINHAMENTOS):
        return
    try:
        WebDriverWait(driver, espera).until(
            EC.frame_to_be_available_and_switch_to_it((By.ID, "contents"))
        )
        return
    except TimeoutException:
        pass

    driver.switch_to.default_content()
    iframes = driver.find_elements(By.TAG_NAME, "iframe")
    for iframe in iframes:
        try:
            driver.switch_to.default_content()
            driver.switch_to.frame(iframe)
            driver.find_element(By.CSS_SELECTOR, "table.table.tabela-padrao, table.tabela-padrao")
            return
        except Exception:
            continue

    if iframes:
        try:
            driver.switch_to.default_content()
            driver.switch_to.frame(iframes[0])
        except Exception:
            pass


def extrair_texto_pdf(caminho_pdf: Optional[str]) -> str:
    if not caminho_pdf:
        return ""
    try:
        reader = PdfReader(caminho_pdf)
        partes: List[str] = []
        for page in reader.pages:
            partes.append(page.extract_text() or "")
        return "\n".join(partes).strip()
    except Exception as e:
        print(f"   ❌ Erro ao ler PDF: {e}")
        return ""


# ==============================================================================
# PONTOS EXCLUSIVOS DA ABA "OUTRAS UNIDADES"
# ==============================================================================

def encontrar_tabela_da_aba(driver, silent=False, *, espera=5):
    unidade = os.getenv("SISP_UNIDADE", "").strip()
    if unidade and not contexto_unidade_ativo(driver, unidade):
        return None, None, []
    fila = encontrar_pendentes(driver, ABA_ENCAMINHAMENTOS, filtro_recebidos_ativo, espera=espera)
    if fila[0] is None and not silent:
        print("⚠️ A fila Pendentes do filtro Recebidos de outra unidade não está visível.")
    return fila


def baixar_pdf_bo_dropdown(driver) -> Optional[str]:
    """
    Preservado do fluxo de outras unidades:
      1) Clica botão 'Imprimir'
      2) Abre dropdown/menu e clica 'Imprimir registro (com imagens)'
      3) Espera download do PDF
    """
    entrar_no_iframe_conteudo(driver)

    try:
        try:
            btn = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.XPATH, "//button[contains(normalize-space(),'Imprimir') or .//span[contains(normalize-space(),'Imprimir')]]"))
            )
        except TimeoutException:
            btn = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.XPATH, "//a[contains(normalize-space(),'Imprimir') or .//span[contains(normalize-space(),'Imprimir')]]"))
            )

        if not clicar_seguro(driver, btn, "botão 'Imprimir'"):
            return None
    except Exception as e:
        print(f"   ❌ Não achei/cliquei no Imprimir: {e}")
        return None

    xpaths_opcao = [
        f"//*[self::a or self::button or self::li or self::span][contains(normalize-space(), '{OPCAO_IMPRESSAO_ALVO}')]",
        "//*[self::a or self::button or self::li or self::span][contains(translate(normalize-space(), 'IMPRIMIRREGISTROCOMIMAGENS', 'imprimirregistrocomimagens'), 'imprimir registro') and contains(translate(normalize-space(), 'IMAGENS', 'imagens'), 'imagens')]",
        f"//*[contains(@class,'dropdown') or contains(@class,'menu') or contains(@class,'popover')]//*[contains(normalize-space(), '{OPCAO_IMPRESSAO_ALVO}')]",
    ]

    opcao = None
    for xp in xpaths_opcao:
        try:
            opcao = WebDriverWait(driver, 8).until(EC.element_to_be_clickable((By.XPATH, xp)))
            break
        except Exception:
            continue

    if not opcao:
        print("   ❌ Não encontrei a opção do dropdown para imprimir com imagens.")
        return None

    print("   ⏳ Aguardando download via opção do dropdown...")
    anteriores = set(Path(DOWNLOAD_DIR).iterdir())
    if not clicar_seguro(driver, opcao, f"opção '{OPCAO_IMPRESSAO_ALVO}'"):
        return None

    return aguardar_pdf(Path(DOWNLOAD_DIR), anteriores)


# ==============================================================================
# COLETA
# ==============================================================================

def extrair_bo_por_indice(driver, indice_linha: int, linhas_esperadas: int, bos_processados: Set[str]):
    """
    Preserva a lógica exclusiva da aba de outras unidades para interpretar a linha,
    mas endurece o conceito de sucesso real:
      - não marca processado antes da hora
      - exige PDF baixado
      - exige texto extraído minimamente útil
      - exige confirmação no banco
    """
    _, _, linhas = encontrar_tabela_da_aba(driver, silent=True)
    if not linhas or indice_linha >= len(linhas):
        return None

    tr = linhas[indice_linha]

    try:
        tds = tr.find_elements(By.TAG_NAME, "td")
        if len(tds) < 3:
            return None

        col_texts = [(td.text or "").strip() for td in tds]

        cand0 = col_texts[0] if len(col_texts) > 0 else ""
        cand1 = col_texts[1] if len(col_texts) > 1 else ""

        if cand0 in ("EE", "EI") or len(cand0) <= 3:
            numero_bo = cand1
            natureza = col_texts[2] if len(col_texts) > 2 else ""
            unidade = col_texts[4] if len(col_texts) > 4 else ""
            data_hora = col_texts[5] if len(col_texts) > 5 else ""
        else:
            numero_bo = cand0
            natureza = col_texts[1] if len(col_texts) > 1 else ""
            unidade = col_texts[3] if len(col_texts) > 3 else ""
            data_hora = col_texts[4] if len(col_texts) > 4 else ""

        municipio = (unidade.split(" - ", 1)[0].strip() if unidade else "")
        descricao = natureza

        linha_txt = (tr.text or "").strip()

        padroes = [
            r"\d+/\d{4}-[A-Z0-9]+-[0-9]{5}\.\d{4}\.\d{7}",
            r"\d+/\d{4}-BO-[0-9]{5}\.\d{4}\.\d{7}",
            r"BO-[0-9]{5}\.\d{4}\.\d{7}",
        ]

        def _match_any(txt: str) -> str:
            for p in padroes:
                m = re.search(p, txt or "")
                if m:
                    return m.group(0).strip()
            return ""

        achado = _match_any(numero_bo)
        if not achado:
            achado = _match_any(linha_txt)

        if achado:
            numero_bo = achado

        if not numero_bo or numero_bo in ("EE", "EI"):
            print(f"   ⚠️ Não consegui extrair número do BO desta linha. Conteúdo: {linha_txt[:160]}...")
            return None

    except StaleElementReferenceException:
        print("   ⚠️ Linha stale (DOM mudou). Pulando esta linha.")
        return None
    except Exception as e:
        print(f"   ⚠️ Erro ao extrair dados da linha: {e}")
        return None

    if numero_bo in bos_processados or bo_tem_texto_completo_salvo(numero_bo):
        return None

    abriu = False
    try:
        caminho_pdf = pdf_ja_baixado(get_connection(), numero_bo)
        if not caminho_pdf:
            links = tr.find_elements(By.TAG_NAME, "a")
            link_bo = next((link for link in links if link.is_displayed()), tr)
            abriu = clicar_seguro(driver, link_bo, "Link do BO")
            if not abriu:
                return None
            entrar_no_iframe_conteudo(driver)
            caminho_pdf = baixar_pdf_bo_dropdown(driver)
        if not caminho_pdf:
            return None

        texto = salvar_extracao_pdf(
            caminho_pdf, extrair_texto_pdf,
            lambda texto, pdf: inserir_bo_no_banco(numero_bo, data_hora, unidade, natureza, municipio, texto, pdf),
        )
        if texto:
            bos_processados.add(numero_bo)
            return numero_bo, data_hora, natureza, texto, caminho_pdf
    except Exception as exc:
        print(f"Falha ao coletar o BO {numero_bo}: {exc}")
    finally:
        if abriu:
            voltar_aos_pendentes(driver, encontrar_tabela_da_aba, ABA_ENCAMINHAMENTOS, selecionar_filtro_recebidos)
    return None


def coletar_bos_da_pagina(driver, bos_processados: Set[str], pagina=1, linhas_conferidas=0):
    return coletar_pagina_pendentes(driver, encontrar_tabela_da_aba, extrair_bo_por_indice,
                                   clicar_seguro, bos_processados, pagina, linhas_conferidas)


def ir_para_proxima_pagina(driver):
    return avancar_pendentes(driver, encontrar_tabela_da_aba, clicar_seguro)


# ==============================================================================
# MAIN
# ==============================================================================

def coletar(driver):
    print("🚀 Iniciando Raspador SISP - Recebidos de outra unidade...")

    init_db_schema()
    bos_existentes = carregar_bos_existentes()
    bos_relacionados_pular = carregar_bos_relacionados_para_pular()

    print(f"📚 BOs já existentes no banco: {len(bos_existentes)}")
    print(f"🧷 BOs marcados como 'registro relacionado' (pular): {len(bos_relacionados_pular)}")

    abrir_login_sisp(driver)
    unidade = os.getenv("SISP_UNIDADE", "").strip()

    def fila_identificada(d):
        return encontrar_tabela_da_aba(d, silent=True, espera=0)[0] is not None

    if not aguardar_fila_coleta(
        driver, f"Encaminhamentos → {ABA_TEXTO_ALVO}",
        fila_identificada,
        lambda d: encontrar_tabela_da_aba(d, silent=True)[0] is not None,
        navegar=navegacao_despachos(unidade, ABA_ENCAMINHAMENTOS, selecionar_filtro_recebidos) if unidade else None,
    ):
        return


    bos_processados = set(bos_existentes) | set(bos_relacionados_pular)
    coletar_paginas_pendentes(driver, bos_processados, coletar_bos_da_pagina, ir_para_proxima_pagina)
    manter_fila_aberta(driver, fila_identificada,
                       navegar=navegacao_despachos(unidade, ABA_ENCAMINHAMENTOS, selecionar_filtro_recebidos)
                       if unidade else None)


def main():
    with reservar_coleta(DB_PATH) as reservada:
        if not reservada:
            print("Já existe uma coleta em execução para este banco.")
            return
        os.makedirs(DOWNLOAD_DIR, exist_ok=True)
        with navegador_sisp(DOWNLOAD_DIR) as driver:
            if driver is not None:
                coletar(driver)


if __name__ == "__main__":
    main()
