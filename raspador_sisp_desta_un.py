import os
import time
import sqlite3
import sys
from pathlib import Path
from typing import Set, Optional, List, Tuple

# Bibliotecas externas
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
from login_sisp import (ABA_REGISTROS, abrir_login_sisp, aguardar_fila_coleta, contexto_unidade_ativo,
                        navegacao_registros_desta_unidade)
from navegador_sisp import navegador_sisp
from dotenv import load_dotenv

# Carrega variáveis de ambiente
load_dotenv()

# ==============================================================================
# CONFIGURAÇÕES
# ==============================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("BOS_DB_PATH", os.path.join(BASE_DIR, "bos.db"))
DOWNLOAD_DIR = os.getenv("BOS_PDF_DIR", os.path.join(BASE_DIR, "pdf_bos"))

# ==============================================================================
# 2. FUNÇÕES DE BANCO DE DADOS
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

    # Garante colunas extras se banco já existir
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
    init_db_schema()
    conn = get_connection()
    cur = conn.cursor()
    existentes: Set[str] = set()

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
                existentes.add(row["numero_bo"])
    except sqlite3.Error:
        pass
    finally:
        conn.close()

    return existentes

def carregar_bos_relacionados_para_pular() -> Set[str]:
    """
    Retorna um set com BOs que já apareceram como 'registro_relacionado'
    em algum BO processado anteriormente. Esses não devem ser raspados.
    """
    init_db_schema()
    conn = get_connection()
    cur = conn.cursor()
    skip: Set[str] = set()

    try:
        cur.execute("""
            SELECT registro_relacionado
            FROM bos
            WHERE registro_relacionado IS NOT NULL
              AND TRIM(registro_relacionado) <> '';
        """)
        rows = cur.fetchall()
        for r in rows:
            s = (r["registro_relacionado"] or "").strip()
            if not s:
                continue
            # aceita lista separada por ';'
            partes = [p.strip() for p in s.split(";") if p.strip()]
            for p in partes:
                skip.add(p)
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

def inserir_bo_no_banco(numero_bo, data_hora, descricao, texto_pdf, caminho_pdf) -> bool:
    conn = get_connection()
    cur = conn.cursor()
    link_pdf = caminho_para_file_url(caminho_pdf) if caminho_pdf else None

    numero_bo = (numero_bo or "").strip()
    data_hora = (data_hora or "").strip()
    descricao = (descricao or "").strip()
    texto_pdf = (texto_pdf or "").strip()

    try:
        cur.execute("""
            SELECT id, texto_completo, link_pdf, natureza, data_hora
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
                None,
                descricao,
                None,
                "",
                texto_pdf,
                link_pdf,
                "PENDENTE"
            ))
            print(f"   💾 BO inserido no banco: {numero_bo} | chars texto = {len(texto_pdf)}")

        else:
            texto_atual = (row["texto_completo"] or "").strip()
            link_atual = (row["link_pdf"] or "").strip()
            natureza_atual = (row["natureza"] or "").strip()
            data_hora_atual = (row["data_hora"] or "").strip()

            atualizar_texto = (not texto_atual and bool(texto_pdf)) or (len(texto_pdf) > len(texto_atual))
            atualizar_link = bool(link_pdf) and not pdf_local(link_atual)
            atualizar_natureza = (not natureza_atual and bool(descricao))
            atualizar_data_hora = (not data_hora_atual and bool(data_hora))

            if atualizar_texto or atualizar_link or atualizar_natureza or atualizar_data_hora:
                cur.execute("""
                    UPDATE bos
                    SET
                        data_hora = CASE
                            WHEN (data_hora IS NULL OR TRIM(data_hora) = '') AND ? <> '' THEN ?
                            ELSE data_hora
                        END,
                        natureza = CASE
                            WHEN (natureza IS NULL OR TRIM(natureza) = '') AND ? <> '' THEN ?
                            ELSE natureza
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
                    descricao, descricao,
                    texto_pdf, texto_pdf,
                    texto_pdf, texto_pdf,
                    atualizar_link, link_pdf,
                    numero_bo
                ))
                print(f"   🔄 BO atualizado no banco: {numero_bo} | chars texto = {len(texto_pdf)}")
            else:
                print(f"   ℹ️ BO já existia e não precisou atualizar: {numero_bo}")

        conn.commit()

        # Confirmação pós-gravação
        cur.execute("""
            SELECT texto_completo
            FROM bos
            WHERE numero_bo = ?;
        """, (numero_bo,))
        row_check = cur.fetchone()
        texto_salvo = ((row_check["texto_completo"] if row_check else "") or "").strip()

        if texto_salvo:
            print(f"   ✅ Confirmação: texto_completo salvo no banco para {numero_bo}.")
            return True

        print(f"   ❌ Falha: BO {numero_bo} ficou sem texto_completo no banco.")
        return False

    finally:
        conn.close()

# ==============================================================================
# 3. FUNÇÕES DE RASPAGEM
# ==============================================================================

def entrar_no_iframe_conteudo(driver, espera=5):
    driver.switch_to.default_content()
    if driver.find_elements(*ABA_REGISTROS):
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
    if not iframes: return
    for iframe in iframes:
        try:
            driver.switch_to.default_content()
            driver.switch_to.frame(iframe)
            try:
                driver.find_element(By.CSS_SELECTOR, "table.table.tabela-padrao")
                return
            except Exception: continue
        except Exception: continue
    try:
        driver.switch_to.default_content()
        driver.switch_to.frame(iframes[0])
    except Exception: pass

def encontrar_tabela_pendentes(driver, min_linhas=None, silent=False, *, espera=5):
    unidade = os.getenv("SISP_UNIDADE", "").strip()
    if unidade and not contexto_unidade_ativo(driver, unidade):
        return None, None, []
    fila = encontrar_pendentes(driver, ABA_REGISTROS, espera=espera)
    if fila[0] is None and not silent:
        print("⚠️ A fila Pendentes de Registros desta Unidade não está visível.")
    return fila

def extrair_texto_pdf(caminho_pdf):
    if not caminho_pdf: return ""
    try:
        reader = PdfReader(caminho_pdf)
        partes = []
        for page in reader.pages:
            partes.append(page.extract_text() or "")
        return "\n".join(partes).strip()
    except Exception as e:
        print(f"   ❌ Erro ao ler PDF: {e}")
        return ""

def clicar_seguro(driver, elemento, descricao="elemento"):
    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", elemento)
        time.sleep(0.5)
        elemento.click()
        print(f"   ✅ Cliquei em {descricao}.")
        return True
    except (ElementClickInterceptedException, StaleElementReferenceException):
        try:
            driver.execute_script("arguments[0].click();", elemento)
            print(f"   ✅ Cliquei em {descricao} via JS.")
            return True
        except Exception: return False
    except Exception as e:
        print(f"   ❌ Erro ao clicar em {descricao}: {e}")
        return False

def baixar_pdf_bo_completo(driver):
    """
    Novo fluxo pós-abertura do BO, seguindo o modelo da outra aba:
      1) Clica no botão 'Imprimir'
      2) No dropdown/menu, clica em 'Imprimir registro (com imagens)'
      3) Aguarda o download do PDF
    """
    entrar_no_iframe_conteudo(driver)

    # Texto alvo da opção no menu/dropdown
    OPCAO_IMPRESSAO_ALVO = "Imprimir registro (com imagens)"

    # 1) Botão Imprimir
    try:
        try:
            botao_imprimir = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((
                    By.XPATH,
                    "//button[contains(normalize-space(),'Imprimir') or .//span[contains(normalize-space(),'Imprimir')]]"
                ))
            )
        except TimeoutException:
            botao_imprimir = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((
                    By.XPATH,
                    "//a[contains(normalize-space(),'Imprimir') or .//span[contains(normalize-space(),'Imprimir')]]"
                ))
            )

        if not clicar_seguro(driver, botao_imprimir, "botão 'Imprimir'"):
            print("   ❌ Não consegui clicar no botão 'Imprimir'.")
            return None

    except Exception as e:
        print(f"   ❌ Não achei/cliquei no botão 'Imprimir': {e}")
        return None

    # 2) Opção do dropdown/menu
    xpaths_opcao = [
        f"//*[self::a or self::button or self::li or self::span][contains(normalize-space(), '{OPCAO_IMPRESSAO_ALVO}')]",
        "//*[self::a or self::button or self::li or self::span][contains(translate(normalize-space(), 'IMPRIMIR REGISTRO (COM IMAGENS)', 'imprimir registro (com imagens)'), 'imprimir registro') and contains(translate(normalize-space(), 'IMAGENS', 'imagens'), 'imagens')]",
        f"//*[contains(@class,'dropdown') or contains(@class,'menu') or contains(@class,'popover')]//*[contains(normalize-space(), '{OPCAO_IMPRESSAO_ALVO}')]",
    ]

    opcao_dropdown = None
    for xp in xpaths_opcao:
        try:
            opcao_dropdown = WebDriverWait(driver, 8).until(
                EC.element_to_be_clickable((By.XPATH, xp))
            )
            break
        except Exception:
            continue

    if not opcao_dropdown:
        print("   ❌ Não encontrei a opção 'Imprimir registro (com imagens)' no dropdown.")
        return None

    print("   ⏳ Aguardando download via opção do dropdown...")
    anteriores = set(Path(DOWNLOAD_DIR).iterdir())
    if not clicar_seguro(driver, opcao_dropdown, f"opção '{OPCAO_IMPRESSAO_ALVO}'"):
        print("   ❌ Não consegui clicar na opção do dropdown.")
        return None

    return aguardar_pdf(Path(DOWNLOAD_DIR), anteriores)

def extrair_bo_por_indice(driver, indice_linha, linhas_esperadas, bos_processados):
    """Só considera sucesso quando baixar PDF, extrair texto e confirmar gravação em texto_completo."""
    _, _, linhas = encontrar_tabela_pendentes(driver, min_linhas=linhas_esperadas)
    if not linhas or indice_linha >= len(linhas):
        return None

    tr = linhas[indice_linha]

    try:
        tds = tr.find_elements(By.TAG_NAME, "td")
        if len(tds) < 3:
            return None
        numero_bo = tds[0].text.strip()
        data_hora = tds[1].text.strip()
        descricao = tds[2].text.strip()
    except StaleElementReferenceException:
        print("   ⚠️ Linha ficou obsoleta. Tentando recuperar...")
        return None

    if not numero_bo or numero_bo in bos_processados or bo_tem_texto_completo_salvo(numero_bo):
        return None

    abriu = False
    try:
        caminho_pdf = pdf_ja_baixado(get_connection(), numero_bo)
        if not caminho_pdf:
            try:
                link_bo = tds[0].find_element(By.TAG_NAME, "a")
            except Exception:
                link_bo = tr
            abriu = clicar_seguro(driver, link_bo, "Link do BO")
            if not abriu:
                return None
            entrar_no_iframe_conteudo(driver)
            caminho_pdf = baixar_pdf_bo_completo(driver)
        if not caminho_pdf:
            return None

        texto = salvar_extracao_pdf(
            caminho_pdf, extrair_texto_pdf,
            lambda texto, pdf: inserir_bo_no_banco(numero_bo, data_hora, descricao, texto, pdf),
        )
        if texto:
            bos_processados.add(numero_bo)
            return numero_bo, data_hora, descricao, texto, caminho_pdf
    except Exception as exc:
        print(f"Falha ao coletar o BO {numero_bo}: {exc}")
    finally:
        if abriu:
            voltar_aos_pendentes(driver, encontrar_tabela_pendentes, ABA_REGISTROS)
    return None

def coletar_bos_da_pagina(driver, bos_processados, pagina=1, linhas_conferidas=0):
    return coletar_pagina_pendentes(driver, encontrar_tabela_pendentes, extrair_bo_por_indice,
                                   clicar_seguro, bos_processados, pagina, linhas_conferidas)

def ir_para_proxima_pagina(driver):
    return avancar_pendentes(driver, encontrar_tabela_pendentes, clicar_seguro)

# ==============================================================================
# 4. MAIN
# ==============================================================================
def coletar(driver):
    print("🚀 Iniciando Raspador SISP com login assistido...")

    init_db_schema()
    bos_existentes = carregar_bos_existentes()
    bos_relacionados_pular = carregar_bos_relacionados_para_pular()

    print(f"📚 BOs já existentes no banco: {len(bos_existentes)}")
    print(f"🧷 BOs marcados como 'registro relacionado' (serão pulados): {len(bos_relacionados_pular)}")

    abrir_login_sisp(driver)
    unidade = os.getenv("SISP_UNIDADE", "").strip()

    def fila_identificada(d):
        return encontrar_tabela_pendentes(d, silent=True, espera=0)[0] is not None

    if not aguardar_fila_coleta(
        driver, "Registros desta Unidade",
        fila_identificada,
        lambda d: encontrar_tabela_pendentes(d, silent=True)[0] is not None,
        navegar=navegacao_registros_desta_unidade(unidade) if unidade else None,
    ):
        return


    bos_processados = set(bos_existentes) | set(bos_relacionados_pular)
    coletar_paginas_pendentes(driver, bos_processados, coletar_bos_da_pagina, ir_para_proxima_pagina)
    manter_fila_aberta(driver, fila_identificada,
                       navegar=navegacao_registros_desta_unidade(unidade) if unidade else None)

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
