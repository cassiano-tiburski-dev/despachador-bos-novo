import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from streamlit.testing.v1 import AppTest

import banco
import enviador_sisp
from login_sisp import HOST_LOGIN, HOST_PORTAL, URL_LOGIN, abrir_login_sisp, aguardar_fila_coleta, confirmar_fila
from login_sisp import (ABA_ENCAMINHAMENTOS, ABA_REGISTROS, FILTRO_RECEBIDOS, HOST_GOV, MODULO_BO,
                        navegacao_despachos, navegacao_registros_desta_unidade,
                        registros_desta_unidade_ativos, selecionar_filtro_recebidos)
from google_gmail import buscar_codigo_sisp_gmail, testar_google
from outlook_graph import (ASSUNTO_SISP, ASSUNTO_TESTE, REMETENTE_SISP, buscar_codigo_sisp,
                           extrair_codigo_sisp, obter_token_leitura_email, testar_outlook)
import raspador_sisp_desta_un as desta
import raspador_sisp_outras_un as outras
from PyPDF2 import PdfWriter
from PyPDF2.generic import DecodedStreamObject, DictionaryObject, NameObject
from jsonschema import ValidationError
from selenium.common.exceptions import ElementClickInterceptedException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from campos_bo import campos_originais
from downloads import aguardar_pdf, reservar_coleta
from filas_sisp import avancar_pendentes, coletar_pagina_pendentes, coletar_paginas_pendentes
from navegador_sisp import navegador_sisp


def resposta_ficticia(instrucoes, entrada, contrato):
    dados = {k: "Não informado" for k in contrato["properties"]}
    dados.update(dict.fromkeys(banco.NOTAS, 250))
    for i, tipo in enumerate(banco.TIPOS, 1):
        dados[f"tipo_despacho_{i}"] = tipo
        dados[f"despacho_{i}"] = f"Minuta fictícia {i}"
    dados["despacho_3"] = ("Sobreste-se o registro. O efetivo limitado e o volume de trabalho exigem priorização. "
                           "A suspensão é temporária. Realizem-se as diligências cabíveis se surgirem novos indícios.")
    dados.update(avaliacao_minuta_1="sugerida", avaliacao_minuta_2="inadequada", avaliacao_minuta_3="cabivel")
    dados["resumo"] = "O comunicante relatou a perda de um objeto."
    return dados


class Piloto(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pasta = Path(tmp.name).resolve()
        self.db = self.pasta / "bos.db"
        self.config_login = self.pasta / "config_login.local.json"
        self.enterContext(patch("config_login_local.ARQUIVO_LOGIN", self.config_login))
        banco.iniciar(self.db)
        with banco.abrir(self.db) as db:
            db.execute("INSERT INTO bos(numero_bo,texto_completo) VALUES('TESTE-01','Relato fictício.')")
        self.unidade = "MAFRA - DPCAMI"
        self.db_unidade = banco.caminho_banco_unidade(self.db, self.unidade)
        banco.iniciar(self.db_unidade, somente_bos=True)
        with banco.abrir(self.db_unidade) as db:
            db.execute("INSERT INTO bos(numero_bo,texto_completo) VALUES('TESTE-UNIDADE','Relato local fictício.')")

    def abrir_painel_da_unidade(self):
        app = AppTest.from_file("app.py").run()
        return app.selectbox(key="unidade_sisp").select(self.unidade).run()

    def test_coleta_da_unidade_envia_selecao_ao_raspador(self):
        id_ficticia = "00000000-0000-4000-8000-000000000005"
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db), BOS_PDF_DIR=str(self.pasta / "pdfs")), \
                patch("subprocess.Popen") as processo:
            app = AppTest.from_file("app.py").run()
            rotulo = "Obter registros desta unidade"
            self.assertTrue(next(b for b in app.button if b.label == rotulo).disabled)
            self.assertTrue({"Login em duas etapas facilitado", "Outlook", "Google"} <= {t.label for t in app.tabs})
            app.text_input(key="cpf_sisp_login").input("111.111.111-11")
            app.text_input(key="outlook_client_id").input(id_ficticia)
            next(b for b in app.button if b.label == "Salvar configuração").click().run()
            self.assertEqual(json.loads(self.config_login.read_text(encoding="utf-8")),
                             {"cpf": "11111111111", "outlook_client_id": id_ficticia})
            app = AppTest.from_file("app.py").run()
            self.assertEqual(app.text_input(key="cpf_sisp_login").value, "11111111111")
            self.assertEqual(app.text_input(key="outlook_client_id").value, id_ficticia)
            app.selectbox(key="unidade_sisp").select("MAFRA - DPCAMI").run()
            next(b for b in app.button if b.label == rotulo).click().run()
            self.assertFalse(app.exception)
        processo.assert_called_once()
        self.assertEqual(Path(processo.call_args.args[0][1]).name, "raspador_sisp_desta_un.py")
        self.assertEqual(processo.call_args.kwargs["env"]["SISP_UNIDADE"], "MAFRA - DPCAMI")
        self.assertEqual(processo.call_args.kwargs["env"]["SISP_USUARIO"], "11111111111")
        self.assertEqual(processo.call_args.kwargs["env"]["OUTLOOK_CLIENT_ID"], id_ficticia)
        self.assertEqual(processo.call_args.kwargs["env"]["BOS_DB_PATH"], str(self.db_unidade))

    def test_config_login_invalida_preserva_valores_salvos(self):
        from config_login_local import salvar_config_login

        salvar_config_login("11111111111", "00000000-0000-4000-8000-000000000005")
        salvos = self.config_login.read_bytes()
        with self.assertRaisesRegex(ValueError, "Microsoft Entra"):
            salvar_config_login("22222222222", "id-invalido")
        self.assertEqual(self.config_login.read_bytes(), salvos)

    def test_coleta_de_recebidos_envia_a_unidade_selecionada(self):
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db), BOS_PDF_DIR=str(self.pasta / "pdfs")), \
                patch("subprocess.Popen") as processo:
            app = AppTest.from_file("app.py").run()
            rotulo = "Obter recebidos de outra unidade"
            self.assertTrue(next(b for b in app.button if b.label == rotulo).disabled)
            app.selectbox(key="unidade_sisp").select("MAFRA - DRP - 09").run()
            next(b for b in app.button if b.label == rotulo).click().run()
            self.assertFalse(app.exception)
        processo.assert_called_once()
        self.assertEqual(Path(processo.call_args.args[0][1]).name, "raspador_sisp_outras_un.py")
        self.assertEqual(processo.call_args.kwargs["env"]["SISP_UNIDADE"], "MAFRA - DRP - 09")
        self.assertEqual(processo.call_args.kwargs["env"]["BOS_DB_PATH"],
                         str(banco.caminho_banco_unidade(self.db, "MAFRA - DRP - 09")))

    def test_configuracao_atualiza_lista_da_coleta_e_remove_unidade_selecionada(self):
        unidade = "UNIDADE FICTÍCIA"
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)):
            app = AppTest.from_file("app.py").run()
            self.assertIn("Configurações", [aba.label for aba in app.tabs])
            app.text_input(key="nome_nova_unidade").input(unidade)
            next(b for b in app.button if b.label == "Cadastrar unidade").click().run()
            self.assertIn(unidade, app.selectbox(key="unidade_sisp").options)
            app.selectbox(key="unidade_sisp").select(unidade)
            app.selectbox(key="excluir_unidade").select(unidade).run()
            next(b for b in app.button if b.label == "Remover unidade").click().run()
            self.assertFalse(app.exception)
            self.assertNotIn(unidade, app.selectbox(key="unidade_sisp").options)
            self.assertIsNone(app.selectbox(key="unidade_sisp").value)
        with banco.abrir(self.db) as db:
            self.assertNotIn(unidade, banco.listar_unidades(db))
            with self.assertRaisesRegex(ValueError, "já está cadastrada"):
                banco.cadastrar_unidade(db, "  papanduva - dpcº  ")

    def test_destinatario_das_configuracoes_aparece_na_minuta(self):
        nome = "Policial fictícia"
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)):
            app = self.abrir_painel_da_unidade()
            app.text_input(key="cadastro_nome").input(nome)
            botao = next(b for b in app.button if b.key == "FormSubmitter:cadastro-Cadastrar destinatário")
            botao.click().run()
            self.assertFalse(app.exception)
            self.assertIn(nome, next(s for s in app.selectbox if s.label == "Destinatário").options)

    def test_trocar_unidade_isola_ficha_rascunho_e_remessa(self):
        outra = "MAFRA - DRP - 09"
        db_outra = banco.caminho_banco_unidade(self.db, outra)
        banco.iniciar(db_outra, somente_bos=True)
        with banco.abrir(db_outra) as db:
            db.execute("""INSERT INTO bos(numero_bo, texto_completo, despacho_1, despacho_aprovado, decisao_bo, status_envio_sisp)
                          VALUES ('BO-DE-OUTRA-UNIDADE', 'Texto fictício.', 'Minuta da outra unidade', 1, ?, 'PRONTO_PARA_ENVIAR')""",
                       (banco.TIPOS[0],))
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)), patch("subprocess.Popen") as processo, \
                patch("navegador_sisp.perfil_sisp_disponivel", return_value=True):
            app = self.abrir_painel_da_unidade()
            self.assertIn("TESTE-UNIDADE", [s.value for s in app.subheader])
            next(campo for campo in app.text_area if campo.label == "Minuta 1").input("Rascunho da primeira unidade").run()
            app.selectbox(key="unidade_sisp").select(outra).run()
            self.assertIn("BO-DE-OUTRA-UNIDADE", [s.value for s in app.subheader])
            self.assertNotIn("TESTE-UNIDADE", [s.value for s in app.subheader])
            self.assertEqual(next(campo for campo in app.text_area if campo.label == "Minuta 1").value, "Minuta da outra unidade")
            for rotulo in ("Enviar registros desta unidade", "Enviar recebidos de outra unidade"):
                next(b for b in app.button if b.label == rotulo).click().run()
            self.assertFalse(app.exception)
        ambientes = [chamada.kwargs["env"] for chamada in processo.call_args_list]
        self.assertEqual([ambiente["SISP_FILA_REMESSA"] for ambiente in ambientes], ["registros", "recebidos"])
        for ambiente in ambientes:
            self.assertEqual(ambiente["BOS_DB_PATH"], str(db_outra))
            self.assertEqual(ambiente["SISP_UNIDADE"], outra)

    def test_exclusao_em_lote_so_afeta_bos_confirmados_na_unidade(self):
        outra = banco.caminho_banco_unidade(self.db, "MAFRA - DRP - 09")
        banco.iniciar(outra, somente_bos=True)
        with banco.abrir(outra) as db:
            db.execute("INSERT INTO bos(numero_bo) VALUES ('TESTE-UNIDADE')")
        with banco.abrir(self.db_unidade) as db:
            db.executemany("INSERT INTO bos(numero_bo, status_envio_sisp) VALUES (?, ?)", [
                ("TESTE-SEGUNDO", "PENDENTE"), ("TESTE-FICA", "PENDENTE"),
                ("TESTE-EM-ENVIO", "EM_ENVIO"), ("TESTE-ENVIADO", "ENVIADO"),
            ])

        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)):
            app = self.abrir_painel_da_unidade()
            next(c for c in app.checkbox if c.label == "Mostrar BOs já decididos").check().run()
            selecao = next(s for s in app.multiselect if s.label == "BOs para excluir")
            self.assertNotIn("TESTE-EM-ENVIO", selecao.options)
            self.assertNotIn("TESTE-ENVIADO", selecao.options)
            selecao.set_value(["TESTE-UNIDADE", "TESTE-SEGUNDO"]).run()
            self.assertTrue(next(b for b in app.button if b.label == "Excluir BOs selecionados").disabled)
            next(c for c in app.checkbox if c.label == "Confirmo a exclusão de 2 BO(s)").check().run()
            next(b for b in app.button if b.label == "Excluir BOs selecionados").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any("2 BO(s) excluído(s)" in s.value for s in app.success))

        with banco.abrir(self.db_unidade) as db:
            restantes = {r[0] for r in db.execute("SELECT numero_bo FROM bos")}
        self.assertEqual(restantes, {"TESTE-FICA", "TESTE-EM-ENVIO", "TESTE-ENVIADO"})
        with banco.abrir(outra) as db:
            self.assertEqual(db.execute("SELECT numero_bo FROM bos").fetchone()[0], "TESTE-UNIDADE")

    def test_exclusao_em_lote_reverte_tudo_se_um_bo_entrou_em_envio(self):
        with banco.abrir(self.db_unidade) as db:
            db.execute("INSERT INTO bos(numero_bo, status_envio_sisp) VALUES ('TESTE-EM-ENVIO', 'PENDENTE')")
            selecionados = [tuple(r) for r in db.execute("SELECT id, numero_bo, revisao FROM bos ORDER BY id")]
            db.execute("UPDATE bos SET status_envio_sisp='EM_ENVIO' WHERE numero_bo='TESTE-EM-ENVIO'")
        with self.assertRaisesRegex(ValueError, "A seleção mudou"), banco.abrir(self.db_unidade) as db:
            banco.excluir_bos(db, selecionados)
        with banco.abrir(self.db_unidade) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bos").fetchone()[0], 2)

    def test_remessa_avisa_no_painel_se_fila_vazia_ou_perfil_em_uso(self):
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)), patch("subprocess.Popen") as processo, \
                patch("navegador_sisp.perfil_sisp_disponivel", return_value=False):
            app = self.abrir_painel_da_unidade()
            rotulos = ("Enviar registros desta unidade", "Enviar recebidos de outra unidade")
            self.assertTrue(all(next(b for b in app.button if b.label == r).disabled for r in rotulos))
            self.assertTrue(any("Nenhum BO aprovado" in c.value for c in app.caption))
            processo.assert_not_called()

            with banco.abrir(self.db_unidade) as db:
                db.execute("""UPDATE bos SET status_envio_sisp='PRONTO_PARA_ENVIAR', despacho_aprovado=1,
                              despacho_1='Minuta teste', decisao_bo=?""", (banco.TIPOS[0],))
            app.run()
            next(b for b in app.button if b.label == rotulos[0]).click().run()
            self.assertTrue(any("Chrome do SISP está em uso" in aviso.value for aviso in app.warning))
            processo.assert_not_called()

    def test_enviador_sem_aprovados_nao_abre_chrome(self):
        with patch.dict(os.environ, SISP_UNIDADE=self.unidade, SISP_FILA_REMESSA="registros"), \
                patch.object(enviador_sisp, "DB_PATH", str(self.db_unidade)), \
                patch.object(enviador_sisp, "navegador_sisp") as navegador:
            enviador_sisp.main()
            navegador.assert_not_called()

    def test_remessa_recebidos_aguarda_fila_e_mantem_ausente_aprovado(self):
        driver, celula, campo, botao = Mock(), Mock(), Mock(), Mock()
        campo.get_attribute.return_value = ""
        aprovados = [{"id": 1, "numero_bo": "BO-DA-OUTRA-FILA"}, {"id": 2, "numero_bo": "BO-DESTA-FILA"}]
        with patch.multiple(enviador_sisp, **{
            nome: Mock() for nome in ("contexto_unidade_ativo", "controles_pesquisa_fila", "navegacao_despachos",
                                      "abrir_login_sisp", "aguardar_fila_automatica", "encontrar_pendentes",
                                      "encontrar_bo_na_lista", "reservar", "processar_envio_bo")
        }), patch("enviador_sisp.time.sleep"), patch("builtins.input", side_effect=AssertionError("Remessa pediu Enter")):
            enviador_sisp.controles_pesquisa_fila.return_value = (campo, botao)
            enviador_sisp.encontrar_pendentes.return_value = (Mock(), Mock(), [])
            enviador_sisp.aguardar_fila_automatica.side_effect = TimeoutException()
            enviador_sisp.remeter(driver, self.unidade, "recebidos", aprovados)
            enviador_sisp.encontrar_bo_na_lista.assert_not_called()
            enviador_sisp.reservar.assert_not_called()

            enviador_sisp.aguardar_fila_automatica.side_effect = None
            enviador_sisp.encontrar_bo_na_lista.side_effect = [None, celula]
            enviador_sisp.remeter(driver, self.unidade, "recebidos", aprovados)
            enviador_sisp.navegacao_despachos.assert_called_with(
                self.unidade, ABA_ENCAMINHAMENTOS, selecionar_filtro_recebidos
            )
            enviador_sisp.encontrar_bo_na_lista.assert_called_with(
                driver, aprovados[1]["numero_bo"], self.unidade, ABA_ENCAMINHAMENTOS,
                enviador_sisp.filtro_recebidos_ativo, 1,
            )
            enviador_sisp.reservar.assert_called_once_with(aprovados[1])
            enviador_sisp.processar_envio_bo.assert_called_once_with(driver, aprovados[1], celula)

    def test_busca_para_remessa_exige_numero_exato_na_coluna_de_registro(self):
        driver, campo, botao = Mock(), Mock(), Mock()
        numero = "1234/2026-BO-00001.2026.0000001"
        exata = Mock(text=numero)
        prefixo = Mock(text=numero + "0")
        outra_coluna, linha_prefixo, linha_exata = Mock(), Mock(), Mock()
        outra_coluna.find_elements.return_value = [exata, Mock(text="outro número")]
        linha_prefixo.find_elements.return_value = [Mock(text="EE"), prefixo]
        linha_exata.find_elements.return_value = [Mock(text="EE"), exata]
        with patch.object(enviador_sisp, "contexto_unidade_ativo", return_value=True), \
                patch.object(enviador_sisp, "controles_pesquisa_fila", return_value=(campo, botao)), \
                patch.object(enviador_sisp, "_click_seguro", return_value=True) as clicar, \
                patch.object(enviador_sisp, "encontrar_pendentes",
                             return_value=(Mock(), Mock(), [outra_coluna, linha_prefixo, linha_exata])):
            resultado = enviador_sisp.encontrar_bo_na_lista(driver, numero, self.unidade, ABA_ENCAMINHAMENTOS, None, 1)

        self.assertIs(resultado, exata)
        clicar.assert_called_once_with(driver, botao)

    def test_remessa_reconhece_pesquisa_fora_do_painel_e_aguarda_a_tabela(self):
        driver, aba, painel, grupo, campo, botao, linha = (Mock() for _ in range(7))
        aba.get_attribute.side_effect = {"aria-selected": "true", "aria-controls": "REGISTROS_DESTA_UNIDADE-panel"}.get
        painel.find_elements.return_value = []
        campo.find_elements.return_value = [grupo]
        grupo.find_elements.return_value = [botao]
        numero = "4321/2026-BO-00002.2026.0000002"
        campo.get_attribute.return_value = numero
        celula = Mock(text=numero)
        linha.find_elements.return_value = [celula]
        elementos = {ABA_REGISTROS: [aba], (By.ID, "REGISTROS_DESTA_UNIDADE-panel"): [painel],
                     (By.CSS_SELECTOR, "input[placeholder^='Filtrar despachos']"): [campo]}
        driver.find_elements.side_effect = lambda *chave: elementos.get(chave, [])
        bo = {"numero_bo": numero}
        lista_visivel = False

        def aguardar(d, verifica, *, navegar):
            nonlocal lista_visivel
            self.assertFalse(verifica(d))
            lista_visivel = True
            self.assertTrue(verifica(d))
            campo.send_keys.assert_not_called()

        def resultado_pesquisa(*_):
            return (Mock(), Mock(), [linha]) if lista_visivel else (None, None, [])

        with patch.multiple(enviador_sisp, contexto_unidade_ativo=Mock(return_value=True),
                            abrir_login_sisp=Mock(), aguardar_fila_automatica=Mock(side_effect=aguardar),
                            encontrar_pendentes=Mock(side_effect=resultado_pesquisa),
                            _click_seguro=Mock(return_value=True), reservar=Mock(return_value=True),
                            processar_envio_bo=Mock()), patch("enviador_sisp.time.sleep"):
            self.assertTrue(enviador_sisp.remeter(driver, self.unidade, "registros", [bo]))
            self.assertEqual(enviador_sisp._click_seguro.call_count, 2)
            enviador_sisp.processar_envio_bo.assert_called_once_with(driver, bo, celula)
        self.assertEqual([c.args for c in campo.send_keys.call_args_list],
                         [(Keys.CONTROL, "a"), (Keys.BACKSPACE,), (numero,), (Keys.CONTROL, "a"), (Keys.BACKSPACE,)])

    def test_remessa_mantem_o_navegador_ate_fechar_a_janela(self):
        ambiente = {"SISP_UNIDADE": self.unidade, "SISP_FILA_REMESSA": "registros"}
        driver, ciclo = Mock(), Mock()
        aprovados = [{"numero_bo": "BO-FICTICIO"}]
        ciclo.__enter__ = Mock(return_value=driver)
        ciclo.__exit__ = Mock(return_value=False)
        with patch.dict(os.environ, ambiente), patch.object(enviador_sisp, "navegador_sisp", return_value=ciclo), \
                patch.object(enviador_sisp, "buscar_bos_para_envio", return_value=aprovados), \
                patch.object(enviador_sisp, "remeter", return_value=True) as remeter, \
                patch.object(type(driver), "window_handles", new_callable=PropertyMock, create=True) as janelas, \
                patch("enviador_sisp.time.sleep") as esperar:
            janelas.side_effect = [["SISP"], ["SISP"], []]
            esperar.side_effect = lambda _: ciclo.__exit__.assert_not_called()
            enviador_sisp.main()
        remeter.assert_called_once_with(driver, self.unidade, "registros", aprovados)
        self.assertEqual(esperar.call_count, 2)
        ciclo.__exit__.assert_called_once()

    def test_coletas_restauram_a_fila_e_aguardam_o_fechamento_da_janela(self):
        casos = ((desta, "encontrar_tabela_pendentes", "navegacao_registros_desta_unidade"),
                 (outras, "encontrar_tabela_da_aba", "navegacao_despachos"))
        for modulo, nome_busca, nome_navegacao in casos:
            with self.subTest(arquivo=modulo.__name__):
                driver, ciclo = Mock(), Mock()
                ciclo.__enter__ = Mock(return_value=driver)
                ciclo.__exit__ = Mock(return_value=False)
                with (patch.dict(os.environ, {"SISP_UNIDADE": self.unidade}),
                      patch.object(modulo, "DB_PATH", str(self.db)),
                      patch.object(modulo, "DOWNLOAD_DIR", str(self.pasta / "pdfs")),
                      patch.object(modulo, "navegador_sisp", return_value=ciclo),
                      patch.object(modulo, "init_db_schema"),
                      patch.object(modulo, "carregar_bos_existentes", return_value=set()),
                      patch.object(modulo, "carregar_bos_relacionados_para_pular", return_value=set()),
                      patch.object(modulo, "abrir_login_sisp"),
                      patch.object(modulo, "aguardar_fila_coleta", return_value=True),
                      patch.object(modulo, "coletar_bos_da_pagina", return_value=([], 0, 0)),
                      patch.object(modulo, nome_busca, return_value=(None, None, [])),
                      patch.object(modulo, nome_navegacao) as navegar,
                      patch("filas_sisp.aguardar_fila_automatica") as restaurar,
                      patch.object(type(driver), "window_handles", new_callable=PropertyMock, create=True) as janelas,
                      patch("navegador_sisp.time.sleep") as esperar):
                    janelas.side_effect = [["SISP"], ["SISP"], []]

                    def conferencia(_):
                        restaurar.assert_called_once()
                        ciclo.__exit__.assert_not_called()

                    esperar.side_effect = conferencia
                    modulo.main()

                self.assertIs(restaurar.call_args.args[0], driver)
                self.assertIs(restaurar.call_args.kwargs["navegar"], navegar.return_value)
                if modulo is outras:
                    self.assertIs(navegar.call_args.args[2], selecionar_filtro_recebidos)
                self.assertEqual(esperar.call_count, 2)
                ciclo.__exit__.assert_called_once()

    def test_paginacao_coleta_segunda_pagina_mesmo_quando_voltar_retorna_a_primeira(self):
        atual = 1
        conferidos = []
        linhas = {1: [Mock(text="BO-1")], 2: [Mock(text="BO-2"), Mock(text="BO-3")]}
        proximo, titulo_resolvidos, proximo_resolvidos = Mock(tag_name="button"), Mock(tag_name="h5"), Mock()
        proximo.get_attribute.return_value = None
        proximo.find_element.return_value.get_attribute.return_value = None
        tab1, tab2 = Mock(), Mock()
        cartao = Mock()
        cartao.find_elements.return_value = []
        tab1.find_elements.return_value = [proximo]
        tab2.find_elements.return_value = [titulo_resolvidos, proximo_resolvidos]

        def buscar(_, **opcoes):
            return cartao, (tab1 if atual == 1 else tab2), linhas[atual]

        def clicar(_, controle, descricao):
            nonlocal atual
            self.assertIs(controle, proximo)
            atual = 2
            return True

        def extrair(_, indice, quantidade, processados):
            nonlocal atual
            numero = linhas[atual][indice].text
            conferidos.append(numero)
            if numero in processados:
                return None
            atual = 1
            return numero

        def coletar(driver, processados, pagina, conferidos):
            return coletar_pagina_pendentes(driver, buscar, extrair, clicar, processados, pagina, conferidos)

        coletar_paginas_pendentes(Mock(), {"BO-1"}, coletar,
                                  lambda d: avancar_pendentes(d, buscar, clicar))
        self.assertEqual(conferidos, ["BO-1", "BO-2", "BO-3"])
        self.assertEqual(atual, 2)

    def test_paginacao_aguarda_fila_completa_e_confere_53_pendentes(self):
        atual = 0
        zeros = 4
        parciais = 2
        conferidos = []
        cartao, tabela, proximo = Mock(), Mock(), Mock(tag_name="button")
        cartao.find_elements.return_value = [Mock(text="Pendentes (53)")]
        cartao_vazio = Mock()
        cartao_vazio.find_elements.side_effect = lambda by, _: [Mock(text="Pendentes (0)")] if by == By.CSS_SELECTOR else []
        proximo.get_attribute.return_value = None
        proximo.find_element.return_value.get_attribute.return_value = None
        paginas = [[Mock(text=f"BO-{n}") for n in range(inicio, min(inicio + 10, 54))]
                   for inicio in range(1, 54, 10)]
        tabela.find_elements.return_value = [proximo]

        def buscar(_, **opcoes):
            nonlocal zeros, parciais
            if zeros:
                zeros -= 1
                return cartao_vazio, None, []
            if parciais:
                parciais -= 1
                return cartao, tabela, paginas[atual][:1]
            return cartao, tabela, paginas[atual]

        def clicar(*args):
            nonlocal atual, parciais
            atual += 1
            parciais = 2
            return True

        def extrair(_, indice, total, processados):
            self.assertEqual(parciais, 0)
            self.assertEqual(total, len(paginas[atual]))
            numero = paginas[atual][indice].text
            conferidos.append(numero)
            return numero

        def coletar(driver, processados, pagina, vistos):
            return coletar_pagina_pendentes(driver, buscar, extrair, clicar, processados, pagina, vistos)

        driver = Mock()

        def aguardar(condicao):
            for _ in range(8):
                resultado = condicao(driver)
                if resultado:
                    return resultado
            raise TimeoutException()

        with (patch("filas_sisp.WebDriverWait") as espera,
              patch("filas_sisp.monotonic", side_effect=(0, 15, 30, 45))):
            espera.return_value.until.side_effect = aguardar
            coletar_paginas_pendentes(driver, set(), coletar, lambda d: avancar_pendentes(d, buscar, clicar))
        self.assertEqual(conferidos, [f"BO-{n}" for n in range(1, 54)])

    def test_paginacao_confirma_zero_so_depois_de_um_minuto_sem_indicador_de_carga(self):
        agora = 0
        driver, cartao, extrair = Mock(), Mock(), Mock()
        titulo = Mock(text="Pendentes (0)")

        def elementos(by, _):
            if by == By.CSS_SELECTOR:
                return [titulo]
            return [Mock()] if agora == 45 else []

        def aguardar(condicao):
            nonlocal agora
            for agora in (0, 30, 45, 46, 105):
                self.assertFalse(condicao(driver))
            agora = 106
            return condicao(driver)

        cartao.find_elements.side_effect = elementos
        buscar = Mock(return_value=(cartao, None, []))
        with (patch("filas_sisp.WebDriverWait") as espera,
              patch("filas_sisp.monotonic", side_effect=lambda: agora)):
            espera.return_value.until.side_effect = aguardar
            resultado = coletar_pagina_pendentes(driver, buscar, extrair, Mock(), set(), 1, 0)
        self.assertEqual(resultado, ([], 0, 0))
        extrair.assert_not_called()

    def test_paginacao_nao_anuncia_conclusao_com_contador_pendente(self):
        with patch("builtins.print") as saida:
            coletar_paginas_pendentes(Mock(), set(), Mock(return_value=(["BO-1"], 1, 53)), Mock(return_value=False))
        mensagens = "\n".join(str(chamada.args[0]) for chamada in saida.call_args_list)
        self.assertIn("A fila indica 53 pendentes", mensagens)
        self.assertNotIn("Coleta finalizada", mensagens)

    def test_paginacao_sinaliza_quando_o_sisp_nao_avanca(self):
        controle, tabela = Mock(tag_name="a"), Mock()
        tabela.find_elements.return_value = [controle]
        controle.get_attribute.return_value = None
        controle.find_element.return_value.get_attribute.return_value = None
        buscar = Mock(return_value=(Mock(), tabela, [Mock(text="BO-1")]))
        with patch("filas_sisp.WebDriverWait") as aguardar:
            aguardar.return_value.until.side_effect = TimeoutException()
            with self.assertRaisesRegex(RuntimeError, "não exibiu a próxima página"):
                avancar_pendentes(Mock(), buscar, Mock(return_value=True))

    def test_bo_anterior_so_aparece_na_unidade_atribuida(self):
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)):
            app = self.abrir_painel_da_unidade()
            self.assertNotIn("TESTE-01", [s.value for s in app.subheader])
            next(s for s in app.selectbox if s.label == "Unidade de destino").select(self.unidade)
            next(s for s in app.multiselect if s.label == "BOs anteriores").select("TESTE-01")
            next(b for b in app.button if b.label == "Atribuir BOs à unidade").click().run()
            self.assertFalse(app.exception)
        with banco.abrir(self.db_unidade) as db:
            self.assertEqual(db.execute("SELECT texto_completo FROM bos WHERE numero_bo='TESTE-01'").fetchone()[0],
                             "Relato fictício.")
        with banco.abrir(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bos").fetchone()[0], 1)
            self.assertEqual(banco.listar_bos_anteriores(db), [])
        with self.assertRaisesRegex(ValueError, "já foi atribuído"):
            banco.atribuir_bos_anteriores(self.db, "MAFRA - DRP - 09", ["TESTE-01"])

    def test_outlook_so_consulta_apos_clicar(self):
        id_ficticia = "00000000-0000-4000-8000-000000000001"
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db), OUTLOOK_CLIENT_ID=id_ficticia), \
                patch("outlook_graph.testar_outlook", return_value=datetime(2026, 1, 1, tzinfo=timezone.utc)) as consulta:
            app = AppTest.from_file("app.py").run()
            consulta.assert_not_called()
            next(b for b in app.button if b.label == "Testar conexão com Outlook").click().run()
            consulta.assert_called_once_with(id_ficticia)
            self.assertFalse(app.exception)
            self.assertTrue(any(ASSUNTO_TESTE in sucesso.value for sucesso in app.success))

    @patch("outlook_graph.requests.get")
    @patch("msal.PublicClientApplication")
    def test_outlook_consulta_apenas_metadados_da_mensagem_de_teste(self, cliente, get):
        id_ficticia = "00000000-0000-4000-8000-000000000001"
        cliente.return_value.acquire_token_interactive.return_value = {"access_token": "token-ficticio"}
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "value": [{"subject": ASSUNTO_TESTE, "receivedDateTime": "2026-01-01T03:00:00+03:00"}]
        }

        self.assertEqual(testar_outlook(id_ficticia), datetime(2026, 1, 1, tzinfo=timezone.utc))
        cliente.assert_called_once_with(
            id_ficticia, authority="https://login.microsoftonline.com/consumers", exclude_scopes=["offline_access"]
        )
        cliente.return_value.acquire_token_interactive.assert_called_once_with(
            scopes=["Mail.ReadBasic"], prompt="select_account", timeout=120
        )
        get.assert_called_once_with(
            "https://graph.microsoft.com/v1.0/me/messages",
            headers={"Authorization": "Bearer token-ficticio"},
            params={"$filter": "subject eq 'Teste Graph 8421'", "$select": "subject,receivedDateTime", "$top": 1},
            timeout=15,
            allow_redirects=False,
        )

    @patch("outlook_graph.requests.get")
    @patch("msal.PublicClientApplication")
    def test_outlook_mensagem_ausente_e_consentimento_recusado(self, cliente, get):
        id_ficticia = "00000000-0000-4000-8000-000000000001"
        cliente.return_value.acquire_token_interactive.return_value = {"access_token": "token-ficticio"}
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"value": []}
        self.assertIsNone(testar_outlook(id_ficticia))

        get.return_value.reset_mock()
        get.return_value.status_code = 403
        with self.assertRaisesRegex(RuntimeError, "Mail.ReadBasic"):
            testar_outlook(id_ficticia)
        get.return_value.json.assert_not_called()

    def test_outlook_extrai_codigo_sisp_texto_e_html(self):
        texto = "Olá, Alguém solicitou um código para acessar o sistema SISP via Acesso.SC. Por favor, use o código 719262."
        html = "<p>Alguém solicitou um código para acessar o sistema <b>SISP</b>. Por favor, use o código <strong>482910</strong>.</p>"
        self.assertEqual(extrair_codigo_sisp(texto), "719262")
        self.assertEqual(extrair_codigo_sisp(html), "482910")
        self.assertIsNone(extrair_codigo_sisp("Outro sistema. Por favor, use o código 123456."))
        self.assertIsNone(extrair_codigo_sisp("SISP sem código numérico."))

    @patch("outlook_graph.time.sleep")
    @patch("outlook_graph.requests.get")
    def test_outlook_busca_codigo_sisp_filtra_remetente_assunto_e_horario(self, get, dormir):
        inicio = datetime(2026, 12, 10, 17, 40, 0, tzinfo=timezone.utc)
        resposta_antiga = Mock(status_code=200)
        resposta_antiga.json.return_value = {
            "value": [
                {
                    "subject": ASSUNTO_SISP,
                    "from": {"emailAddress": {"address": REMETENTE_SISP}},
                    "receivedDateTime": "2026-12-10T17:39:00Z",
                    "body": {"content": "SISP via Acesso.SC. Por favor, use o código 111111."},
                },
                {
                    "subject": ASSUNTO_SISP,
                    "from": {"emailAddress": {"address": "outro@exemplo.invalid"}},
                    "receivedDateTime": "2026-12-10T17:40:05Z",
                    "body": {"content": "SISP via Acesso.SC. Por favor, use o código 222222."},
                },
            ]
        }
        resposta_valida = Mock(status_code=200)
        resposta_valida.json.return_value = {
            "value": [
                {
                    "subject": ASSUNTO_SISP,
                    "from": {"emailAddress": {"address": REMETENTE_SISP}},
                    "receivedDateTime": "2026-12-10T17:40:08Z",
                    "body": {"content": "Alguém solicitou um código para acessar o sistema SISP via Acesso.SC. Por favor, use o código 654321."},
                }
            ]
        }
        get.side_effect = [resposta_antiga, resposta_valida]

        codigo = buscar_codigo_sisp("token-ficticio", inicio, timeout=10, intervalo=1)
        self.assertEqual(codigo, "654321")
        self.assertEqual(get.call_count, 2)
        dormir.assert_called_once()

        get.side_effect = None
        get.return_value = Mock(status_code=403)
        with self.assertRaisesRegex(RuntimeError, "Mail.Read"):
            buscar_codigo_sisp("token-ficticio", inicio, timeout=1, intervalo=0.1)

    @patch("msal.PublicClientApplication")
    def test_obter_token_leitura_email_solicita_mail_read_sem_offline_access(self, cliente):
        id_ficticia = "00000000-0000-4000-8000-000000000001"
        cliente.return_value.acquire_token_interactive.return_value = {"access_token": "tok"}
        self.assertEqual(obter_token_leitura_email(id_ficticia), "tok")
        cliente.assert_called_once_with(
            id_ficticia, authority="https://login.microsoftonline.com/consumers", exclude_scopes=["offline_access"]
        )
        cliente.return_value.acquire_token_interactive.assert_called_once_with(
            scopes=["Mail.Read"], timeout=120
        )

    def test_google_salva_configuracao_e_so_consulta_apos_clicar(self):
        client_id = "123456-teste.apps.googleusercontent.com"
        client_secret = "segredo-ficticio"
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)), \
                patch("google_gmail.testar_google", return_value=datetime(2026, 1, 1, tzinfo=timezone.utc)) as consulta:
            app = AppTest.from_file("app.py").run()
            consulta.assert_not_called()
            app.text_input(key="cpf_sisp_login_google").input("111.111.111-11")
            app.text_input(key="google_client_id").input(client_id)
            app.text_input(key="google_client_secret").input(client_secret)
            next(b for b in app.button if b.label == "Salvar configuração do Google").click().run()
            salvos = json.loads(self.config_login.read_text(encoding="utf-8"))
            self.assertEqual(salvos["cpf"], "11111111111")
            self.assertEqual(salvos["google_client_id"], client_id)
            self.assertEqual(salvos["google_client_secret"], client_secret)
            next(b for b in app.button if b.label == "Testar conexão com Google").click().run()
            consulta.assert_called_once_with(client_id, client_secret)
            self.assertFalse(app.exception)
            self.assertTrue(any(ASSUNTO_TESTE in sucesso.value for sucesso in app.success))

    @patch("google_gmail.time.sleep")
    @patch("google_gmail.requests.get")
    def test_google_busca_codigo_sisp_filtra_remetente_assunto_e_horario(self, get, dormir):
        import base64

        inicio = datetime(2026, 12, 10, 17, 40, 0, tzinfo=timezone.utc)
        corpo_antigo = base64.urlsafe_b64encode(
            "SISP via Acesso.SC. Por favor, use o código 111111.".encode("utf-8")
        ).decode("ascii")
        corpo_valido = base64.urlsafe_b64encode(
            "<p>Alguém solicitou um código para acessar o sistema <b>SISP</b>. Por favor, use o código <b>987654</b>.</p>".encode("utf-8")
        ).decode("ascii")

        def resp(dados, status=200):
            r = Mock(status_code=status)
            r.json.return_value = dados
            return r

        get.side_effect = [
            resp({"messages": [{"id": "m1"}]}),
            resp({
                "internalDate": str(int(datetime(2026, 12, 10, 17, 39, 0, tzinfo=timezone.utc).timestamp() * 1000)),
                "payload": {
                    "mimeType": "text/plain",
                    "headers": [
                        {"name": "From", "value": f"AcessoSC <{REMETENTE_SISP}>"},
                        {"name": "Subject", "value": ASSUNTO_SISP},
                    ],
                    "body": {"data": corpo_antigo},
                },
            }),
            resp({"messages": [{"id": "m2"}]}),
            resp({
                "internalDate": str(int(datetime(2026, 12, 10, 17, 40, 6, tzinfo=timezone.utc).timestamp() * 1000)),
                "payload": {
                    "mimeType": "multipart/alternative",
                    "headers": [
                        {"name": "From", "value": f"AcessoSC <{REMETENTE_SISP}>"},
                        {"name": "Subject", "value": ASSUNTO_SISP},
                    ],
                    "parts": [{"mimeType": "text/html", "body": {"data": corpo_valido}}],
                },
            }),
        ]

        codigo = buscar_codigo_sisp_gmail("token-google", inicio, timeout=10, intervalo=1)
        self.assertEqual(codigo, "987654")
        dormir.assert_called_once()

        get.side_effect = None
        get.return_value = resp({}, status=403)
        with self.assertRaisesRegex(RuntimeError, "gmail.readonly"):
            buscar_codigo_sisp_gmail("token-google", inicio, timeout=1, intervalo=0.1)

    @patch("google_gmail.requests.get")
    @patch("google_gmail._adquirir_token_google", return_value="token-google")
    def test_google_testar_consulta_mensagem_de_teste(self, adquirir, get):
        ts = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        r_lista = Mock(status_code=200)
        r_lista.json.return_value = {"messages": [{"id": "m-teste"}]}
        r_detalhe = Mock(status_code=200)
        r_detalhe.json.return_value = {
            "internalDate": str(int(ts.timestamp() * 1000)),
            "payload": {"headers": [{"name": "Subject", "value": ASSUNTO_TESTE}]},
        }
        get.side_effect = [r_lista, r_detalhe]

        recebida = testar_google("123-abc.apps.googleusercontent.com", "segredo")
        self.assertEqual(recebida, ts)
        adquirir.assert_called_once_with("123-abc.apps.googleusercontent.com", "segredo", prompt="select_account")

    def test_login_sisp_com_google_preenche_e_envia_cpf_e_codigo(self):
        client_id = "123-abc.apps.googleusercontent.com"
        client_secret = "segredo-google"
        driver = Mock(window_handles=["entrada"], current_window_handle="entrada",
                      current_url=f"https://{HOST_LOGIN}/realms/sisp/login-actions/authenticate")
        campo_cpf = Mock()
        campo_cpf.get_attribute.return_value = ""
        botao_cpf = Mock()
        campo_otp = Mock()
        campo_otp.get_attribute.return_value = ""
        botao_ok = Mock(text="Ok")
        botao_ok.get_attribute.return_value = ""

        def localizar(por, seletor):
            if seletor == "#kc-form-login input[name='username']":
                return [campo_cpf]
            if "#kc-form-login #kc-login" in seletor:
                return [botao_cpf]
            if seletor == "#kc-otp-login-form input[name='otp']":
                return [campo_otp]
            if "#kc-otp-login-form #kc-login" in seletor:
                return [botao_ok]
            return []

        driver.find_elements.side_effect = localizar
        with patch.dict(
            os.environ,
            SISP_USUARIO="111.111.111-11",
            OUTLOOK_CLIENT_ID="",
            SISP_LOGIN_OUTLOOK="0",
            GOOGLE_CLIENT_ID=client_id,
            GOOGLE_CLIENT_SECRET=client_secret,
            SISP_LOGIN_GOOGLE="1",
        ), patch("login_sisp.obter_token_gmail", return_value="tok-g") as obter_token, \
                patch("login_sisp.buscar_codigo_sisp_gmail", return_value="654321") as buscar_codigo:
            abrir_login_sisp(driver)

        obter_token.assert_called_once_with(client_id, client_secret)
        campo_cpf.send_keys.assert_called_once_with("11111111111")
        botao_cpf.click.assert_called_once()
        buscar_codigo.assert_called_once()
        campo_otp.send_keys.assert_called_once_with("654321")
        botao_ok.click.assert_called_once()

    def test_fluxo_interface(self):
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)), patch("motor_codex.consultar", side_effect=resposta_ficticia):
            app = self.abrir_painel_da_unidade()
            def botao(rotulo):
                return next(b for b in app.button if b.label == rotulo)
            botao("Processar pendentes com Codex").click().run()
            self.assertFalse(app.exception)
            avaliacoes = [item.value for item in app.markdown]
            self.assertEqual(avaliacoes.count(":blue[**Opção sugerida pela IA**]"), 1)
            self.assertEqual(avaliacoes.count(":red[**Inadequada segundo a IA**]"), 1)
            self.assertFalse(any(item.value for item in app.checkbox if item.label.startswith("Escolher ")))
            with banco.abrir(self.db_unidade) as db:
                bo = db.execute("SELECT * FROM bos").fetchone()
                self.assertEqual((bo["score_total"], bo["classe_prioridade"], bo["versao_skill"]), (1500, "MÉDIA", 1))
                self.assertFalse(db.execute(f"SELECT id FROM bos WHERE {banco.PENDENTE}").fetchone())
                self.assertIsNone(bo["despacho_aprovado"])
                self.assertEqual(bo["avaliacao_minuta_2"], "inadequada")
            next(s for s in app.checkbox if s.label == "Escolher 1").check().run()
            next(s for s in app.checkbox if s.label == "Escolher 2").check().run()
            self.assertFalse(next(s for s in app.checkbox if s.label == "Escolher 1").value)
            self.assertFalse(any(s.label == "Decisão do delegado" for s in app.selectbox))
            botao("Aprovar e colocar na fila de remessa").click().run()
            self.assertFalse(app.exception)
            with patch.object(enviador_sisp, "DB_PATH", str(self.db_unidade)):
                fila = enviador_sisp.buscar_bos_para_envio()
                self.assertEqual(len(fila), 1)
                item = fila[0]
                self.assertEqual(item["despacho_aprovado"], 2)
                self.assertEqual(item["decisao_bo"], banco.TIPOS[1])
                self.assertTrue(enviador_sisp.reservar(item))
                self.assertFalse(enviador_sisp.reservar(item))
                enviador_sisp.atualizar_status_bo(item["id"], item["revisao"] + 1, "CONFERIR_SISP", "Sem confirmação")
                self.assertEqual(enviador_sisp.buscar_bos_para_envio(), [])
                app.run()
                self.assertTrue(any("CONFERIR_SISP" in w.value for w in app.warning))

    def test_aprovacao_requer_minuta_preenchida(self):
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)):
            app = self.abrir_painel_da_unidade()
            next(s for s in app.checkbox if s.label == "Escolher 1").check().run()
            next(b for b in app.button if b.label == "Aprovar e colocar na fila de remessa").click().run()
            self.assertTrue(any("minuta com texto preenchido" in e.value for e in app.error))
        with banco.abrir(self.db_unidade) as db:
            bo = db.execute("SELECT * FROM bos").fetchone()
            self.assertIsNone(bo["despacho_aprovado"])
            self.assertNotEqual(bo["status_envio_sisp"], "PRONTO_PARA_ENVIAR")

    def test_cadastro_na_ficha_seleciona_destinatario_sem_aprovar(self):
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)):
            app = self.abrir_painel_da_unidade()
            app.text_input(key=f"novo_destinatario_{self.db_unidade.parent.name}_1_nome").input("Destinatária fictícia")
            next(b for b in app.button if b.label == "Cadastrar destinatário").click().run()
            self.assertFalse(app.exception)
            destino = next(s for s in app.selectbox if s.label == "Destinatário")
            self.assertEqual(destino.value, "Destinatária fictícia")
        with banco.abrir(self.db) as db:
            self.assertEqual(db.execute("""SELECT count(*) FROM destinatarios
                                            WHERE nome_exibicao='Destinatária fictícia'""").fetchone()[0], 1)
        with banco.abrir(self.db_unidade) as db:
            self.assertIsNone(db.execute("SELECT despacho_aprovado FROM bos").fetchone()[0])

    def test_analise_nao_sobrescreve_revisao(self):
        with banco.abrir(self.db) as db:
            bo = db.execute("SELECT * FROM bos").fetchone()
            db.execute("UPDATE bos SET despacho_1='Texto editado pelo delegado'")
            with self.assertRaises(ValueError):
                banco.analisar(db, bo, resposta_ficticia)
            self.assertEqual(db.execute("SELECT despacho_1 FROM bos").fetchone()[0], "Texto editado pelo delegado")

    def test_analise_exige_tres_minutas_distintas_e_tipos_fixos(self):
        with banco.abrir(self.db) as db:
            bo = db.execute("SELECT * FROM bos").fetchone()
            dados = resposta_ficticia(None, None, banco.ANALISE)
            casos = [({"tipo_despacho_2": banco.TIPOS[0]}, ValidationError),
                     ({"despacho_3": "   "}, ValueError),
                     ({"despacho_3": dados["despacho_1"]}, ValueError),
                     ({"avaliacao_minuta_1": "cabivel"}, ValueError),
                     ({"avaliacao_minuta_2": "sugerida"}, ValueError)]
            for alteracoes, erro in casos:
                with self.subTest(alteracoes=alteracoes), self.assertRaises(erro):
                    banco.analisar(db, bo, Mock(return_value={**dados, **alteracoes}))
            self.assertTrue(db.execute(f"SELECT 1 FROM bos WHERE {banco.PENDENTE}").fetchone())
            dados.update({f"avaliacao_minuta_{i}": "inadequada" for i in range(1, 4)})
            banco.analisar(db, bo, Mock(return_value=dados))
            gravado = db.execute("SELECT * FROM bos").fetchone()
            for i in range(1, 4):
                self.assertEqual(gravado[f"avaliacao_minuta_{i}"], "inadequada")
                self.assertEqual(gravado[f"despacho_{i}"], dados[f"despacho_{i}"])

    def test_sobrestamento_imediato_com_retomada_condicionada(self):
        dados = resposta_ficticia(None, None, banco.ANALISE)
        with banco.abrir(self.db) as db:
            bo = db.execute("SELECT * FROM bos").fetchone()
            casos = ("Sobreste-se o registro somente se a oitiva não trouxer novos indícios.",
                     "Ouça-se a comunicante. Sobreste-se o registro se persistirem as dúvidas.")
            for minuta in casos:
                with self.subTest(minuta=minuta), self.assertRaisesRegex(ValueError, "ordem prevista"):
                    banco.analisar(db, bo, Mock(return_value={**dados, "despacho_3": minuta}))
            self.assertTrue(db.execute(f"SELECT 1 FROM bos WHERE {banco.PENDENTE}").fetchone())
            banco.analisar(db, bo, Mock(return_value=dados))
            gravado = db.execute("SELECT despacho_3 FROM bos").fetchone()[0]
            self.assertEqual(gravado, dados["despacho_3"])

    def test_pontuacao_independente_das_minutas(self):
        with banco.abrir(self.db_unidade) as db:
            db.execute("""UPDATE bos SET despacho_1='Minuta preservada', despacho_aprovado=1,
                       decisao_bo='VPI instaurada', status_envio_sisp='PRONTO_PARA_ENVIAR'""")
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)):
            app = self.abrir_painel_da_unidade()
            next(s for s in app.slider if s.label == "Gravidade").set_value(1000)
            next(s for s in app.slider if s.label == "Urgência").set_value(750)
            app.run()
            next(b for b in app.button if b.label == "Salvar pontuação").click().run()
            self.assertFalse(app.exception)
        with banco.abrir(self.db_unidade) as db:
            bo = db.execute("SELECT * FROM bos").fetchone()
            self.assertEqual((bo["score_total"], bo["classe_prioridade"]), (1750, "MÉDIA"))
            self.assertEqual((bo["despacho_1"], bo["despacho_aprovado"], bo["status_envio_sisp"]),
                             ("Minuta preservada", 1, "PRONTO_PARA_ENVIAR"))

    def test_origem_dos_campos_do_fato(self):
        texto = """FATO
DATA DO FATO: 01/12/2026
LOCAL  DO  FATO: Bairro fictício,
Município fictício
CEP: 00000-000 / COORDENADAS: indisponíveis
FATOS COMUNICADOS: Dano
ENVOLVIDOS
LOCAL DO FATO: Não usar como fonte para o cabeçalho
"""
        self.assertEqual(campos_originais(texto, "Descrição da fila"), {
            "local_bo": "Bairro fictício, Município fictício", "tipificacao_bo": "Dano",
        })
        self.assertEqual(campos_originais("RELATO: Um endereço só na narrativa.", "Dano"), {
            "local_bo": "", "tipificacao_bo": "Dano",
        })

    def test_historico_das_instrucoes(self):
        dados = {"alteracoes": [{"alvo": "orientacoes", "trecho_atual": "",
                                  "trecho_proposto": "Distinguir relato de conclusão."}],
                 "justificativa": "Preservar a atribuição do relato."}
        with banco.abrir(self.db) as db:
            banco.analisar(db, db.execute("SELECT * FROM bos").fetchone(), resposta_ficticia)
            for pedido in ("Ajustar a redação", "Ajustar o mesmo campo"):
                db.execute("INSERT INTO melhorias(autor,pedido,versao_base,proposta) VALUES('Teste',?,1,?)",
                           (pedido, json.dumps(dados)))
        with banco.abrir(self.db) as db:
            proposta = db.execute("SELECT proposta FROM melhorias WHERE id=1").fetchone()[0]
            banco.publicar(db, 1, proposta)
        with banco.abrir(self.db) as db:
            with self.assertRaises(ValueError):
                banco.publicar(db, 2, proposta)
            self.assertEqual(banco.versao_atual(db)["id"], 2)
            self.assertEqual(db.execute("SELECT versao_skill FROM bos").fetchone()[0], 1)

    def test_atualizacao_da_skill_preserva_historico_e_restauracao(self):
        with banco.abrir(self.db) as db:
            db.execute("UPDATE versoes_skill SET base='Base anterior', base_projeto='Base anterior', "
                       "orientacoes='Orientação publicada'")
            banco.analisar(db, db.execute("SELECT * FROM bos").fetchone(), resposta_ficticia)
        banco.iniciar(self.db)
        banco.iniciar(self.db)
        with banco.abrir(self.db) as db:
            atual = banco.versao_atual(db)
            self.assertEqual((atual["id"], atual["orientacoes"]), (2, "Orientação publicada"))
            self.assertIn("VPI no SPIA", atual["base"])
            self.assertIn("Lei nº 15.438/2026", atual["base"])
            self.assertIn("850", atual["base"])
            self.assertEqual(db.execute("SELECT versao_skill FROM bos").fetchone()[0], 1)
            db.execute("""INSERT INTO versoes_skill(base,orientacoes,origem)
                       SELECT base, orientacoes, 'Restauração da v1' FROM versoes_skill WHERE id=1""")
        banco.iniciar(self.db)
        with banco.abrir(self.db) as db:
            self.assertEqual(banco.versao_atual(db)["origem"], "Restauração da v1")

    def test_pedido_publicacao_restauracao_no_painel(self):
        antes = "Sobreste-se o registro."
        sugerido = "Determino o sobrestamento do registro."
        editado = "Fica sobrestado o registro."
        exemplo = {"alteracoes": [{"alvo": "base", "trecho_atual": antes, "trecho_proposto": sugerido}],
                   "justificativa": "Rever a abertura canônica."}
        with (patch.dict(os.environ, BOS_DB_PATH=str(self.db)),
              patch("motor_codex.consultar", return_value=exemplo) as consultar):
            app = AppTest.from_file("app.py").run()
            self.assertIn("Aprimoramento das instruções", [aba.label for aba in app.tabs])
            def clicar(rotulo):
                next(b for b in app.button if b.label == rotulo).click().run()
                self.assertFalse(app.exception)
            next(c for c in app.text_input if c.label == "Nome do solicitante").input("Pessoa fictícia")
            next(c for c in app.text_area if c.label == "Sugerir melhoria").input("Mudar a abertura do sobrestamento.")
            clicar("Registrar pedido")
            clicar("Preparar proposta com Codex")
            entrada = consultar.call_args.args[1]
            self.assertIn("Regras canônicas", entrada["regras_base"])
            self.assertEqual(entrada["orientacoes_vigentes"], "")
            self.assertEqual(entrada["pedido"], "Mudar a abertura do sobrestamento.")
            self.assertEqual([c.value for c in app.code], [antes, sugerido])
            next(c for c in app.text_area if c.label.startswith("Texto proposto")).input(editado)
            clicar("Salvar ajustes da proposta")
            self.assertEqual([c.value for c in app.code], [antes, editado])
            with banco.abrir(self.db) as db:
                self.assertEqual(banco.versao_atual(db)["id"], 1)
            clicar("Publicar proposta revisada")
            with banco.abrir(self.db) as db:
                atual = banco.versao_atual(db)
                self.assertEqual(atual["id"], 2)
                self.assertEqual(atual["base"], entrada["regras_base"].replace(antes, editado))
                bo = db.execute("SELECT * FROM bos").fetchone()
                with self.assertRaisesRegex(ValueError, "ordem prevista"):
                    banco.analisar(db, bo, resposta_ficticia)
                resposta = resposta_ficticia(None, None, banco.ANALISE)
                resposta["despacho_3"] = resposta["despacho_3"].replace(antes, editado)
                banco.analisar(db, bo, Mock(return_value=resposta))
            with patch("banco.skill", return_value="Uma nova base distribuída com o app."):
                banco.iniciar(self.db)
            with banco.abrir(self.db) as db:
                self.assertEqual(banco.versao_atual(db)["id"], 2)
            clicar("Restaurar esta versão das instruções")
            with banco.abrir(self.db) as db:
                atual = banco.versao_atual(db)
                self.assertEqual((atual["id"], atual["base"], atual["orientacoes"]),
                                 (3, entrada["regras_base"], ""))
                self.assertEqual(db.execute("SELECT publicada FROM melhorias").fetchone()[0], 2)

    def test_proposta_legada_pode_ser_publicada(self):
        proposta = {"compatibilidade": "incompativel", "orientacoes": "Identificar a fonte dos relatos.",
                    "justificativa": "Proposta no formato anterior."}
        payload = json.dumps(proposta)
        with banco.abrir(self.db) as db:
            db.execute("INSERT INTO melhorias(autor,pedido,versao_base,proposta) VALUES('Teste',?,1,?)",
                       ("Indicar a fonte dos relatos.", payload))
        with patch.dict(os.environ, BOS_DB_PATH=str(self.db)):
            app = AppTest.from_file("app.py").run()
            publicar = next(b for b in app.button if b.label == "Publicar proposta revisada")
            self.assertFalse(publicar.disabled)
            publicar.click().run()
            self.assertFalse(app.exception)
        with banco.abrir(self.db) as db:
            self.assertEqual(banco.versao_atual(db)["orientacoes"], proposta["orientacoes"])

    def test_proposta_rejeita_trecho_ambiguo_e_sobreposto(self):
        versao = {"base": "Uma regra. Outra regra.", "orientacoes": ""}
        for trechos, erro in ((["regra"], "exatamente uma vez"),
                              (["Uma regra.", "Uma regra. Outra"], "sobrepostos")):
            proposta = {"justificativa": "Exemplo de alteração.", "alteracoes": [
                {"alvo": "base", "trecho_atual": trecho, "trecho_proposto": "Nova redação"} for trecho in trechos
            ]}
            with self.subTest(trechos=trechos), self.assertRaisesRegex(ValueError, erro):
                banco.aplicar_alteracoes(versao, proposta)

    def test_compatibilidade_banco_antigo(self):
        import sqlite3
        caminho = self.pasta / "copia.db"
        conn = sqlite3.connect(caminho)
        conn.execute("CREATE TABLE bos(id INTEGER PRIMARY KEY,numero_bo TEXT UNIQUE,decisao_bo TEXT)")
        conn.execute("INSERT INTO bos VALUES(42,'BO-LEGADO','IP instaurado')")
        conn.commit()
        conn.close()
        banco.iniciar(caminho)
        banco.iniciar(caminho)
        with banco.abrir(caminho) as db:
            bo = db.execute("SELECT * FROM bos").fetchone()
            self.assertEqual((bo["id"], bo["decisao_bo"], bo["versao_skill"]), (42, "IP instaurado", None))
            self.assertIsNone(bo["avaliacao_minuta_1"])
            self.assertFalse(db.execute(f"SELECT id FROM bos WHERE {banco.PENDENTE}").fetchone())

    def test_download_imediato_e_ambiguo(self):
        antes = set(self.pasta.iterdir())
        primeiro = self.pasta / "primeiro.pdf"
        primeiro.write_bytes(b"PDF de teste")
        self.assertEqual(aguardar_pdf(self.pasta, antes), str(primeiro))
        (self.pasta / "segundo.pdf").write_bytes(b"Outro PDF")
        self.assertIsNone(aguardar_pdf(self.pasta, antes))

    def test_login_assistido_preenche_cpf_no_formulario_do_ciasc(self):
        driver = Mock(window_handles=["entrada"], current_window_handle="entrada",
                      current_url=f"https://{HOST_LOGIN}/realms/sisp/login-actions/authenticate")
        campo = Mock()
        campo.get_attribute.return_value = ""
        driver.find_elements.return_value = [campo]
        with patch.dict(os.environ, SISP_USUARIO="111.111.111-11", OUTLOOK_CLIENT_ID=""):
            abrir_login_sisp(driver)
        driver.get.assert_called_once_with(URL_LOGIN)
        campo.send_keys.assert_called_once_with("11111111111")
        campo.click.assert_not_called()

    def test_login_sisp_com_outlook_preenche_e_envia_cpf_e_codigo(self):
        id_ficticia = "00000000-0000-4000-8000-000000000001"
        driver = Mock(window_handles=["entrada"], current_window_handle="entrada",
                      current_url=f"https://{HOST_LOGIN}/realms/sisp/login-actions/authenticate")
        campo_cpf = Mock()
        campo_cpf.get_attribute.return_value = ""
        botao_cpf = Mock()
        campo_otp = Mock()
        campo_otp.get_attribute.return_value = ""
        botao_reenviar = Mock(text="Reenviar")
        botao_reenviar.get_attribute.return_value = ""
        botao_ok = Mock(text="Ok")
        botao_ok.get_attribute.return_value = ""

        def localizar(por, seletor):
            if seletor == "#kc-form-login input[name='username']":
                return [campo_cpf]
            if "#kc-form-login #kc-login" in seletor:
                return [botao_cpf]
            if seletor == "#kc-otp-login-form input[name='otp']":
                return [campo_otp]
            if "#kc-otp-login-form #kc-login" in seletor:
                return [botao_reenviar, botao_ok]
            return []

        driver.find_elements.side_effect = localizar
        with patch.dict(os.environ, SISP_USUARIO="111.111.111-11", OUTLOOK_CLIENT_ID=id_ficticia, SISP_LOGIN_OUTLOOK="1"), \
                patch("login_sisp.obter_token_leitura_email", return_value="tok") as obter_token, \
                patch("login_sisp.buscar_codigo_sisp", return_value="719262") as buscar_codigo:
            abrir_login_sisp(driver)

        obter_token.assert_called_once_with(id_ficticia)
        campo_cpf.send_keys.assert_called_once_with("11111111111")
        botao_cpf.click.assert_called_once()
        buscar_codigo.assert_called_once()
        campo_otp.send_keys.assert_called_once_with("719262")
        botao_reenviar.click.assert_not_called()
        botao_ok.click.assert_called_once()

    def test_login_sisp_com_outlook_mantem_fallback_manual_se_falhar_ou_desativado(self):
        id_ficticia = "00000000-0000-4000-8000-000000000001"
        driver = Mock(window_handles=["entrada"], current_window_handle="entrada",
                      current_url=f"https://{HOST_LOGIN}/realms/sisp/login-actions/authenticate")
        campo_cpf = Mock()
        campo_cpf.get_attribute.return_value = ""
        driver.find_elements.return_value = [campo_cpf]

        with patch.dict(os.environ, SISP_USUARIO="111.111.111-11", OUTLOOK_CLIENT_ID=id_ficticia, SISP_LOGIN_OUTLOOK="0"), \
                patch("login_sisp.obter_token_leitura_email") as obter_token:
            abrir_login_sisp(driver)
        obter_token.assert_not_called()

        with patch.dict(os.environ, SISP_USUARIO="111.111.111-11", OUTLOOK_CLIENT_ID=id_ficticia, SISP_LOGIN_OUTLOOK="1"), \
                patch("login_sisp.obter_token_leitura_email", side_effect=RuntimeError("cancelado")) as obter_token:
            abrir_login_sisp(driver)
        obter_token.assert_called_once_with(id_ficticia)

    def test_clique_na_tela_inicial_abre_formulario_em_nova_aba(self):
        driver = Mock(window_handles=["portal"], current_window_handle="portal", current_url=URL_LOGIN)
        campo = Mock()
        campo.get_attribute.return_value = ""
        botao = Mock()
        def abrir_formulario():
            if botao.click.call_count == 1:
                raise ElementClickInterceptedException()
            driver.window_handles.append("login")
        def alternar(janela):
            driver.current_window_handle = janela
            driver.current_url = (URL_LOGIN if janela == "portal"
                                  else f"https://{HOST_LOGIN}/realms/sisp/login-actions/authenticate")
        def localizar(por, seletor):
            if driver.current_window_handle == "portal":
                self.assertEqual((por, seletor), (By.CSS_SELECTOR, "app-login .buttons > button.btn.btn-primary"))
                return [botao]
            self.assertEqual((por, seletor), (By.CSS_SELECTOR, "#kc-form-login input[name='username']"))
            return [campo]
        driver.switch_to.window.side_effect = alternar
        driver.find_elements.side_effect = localizar
        botao.click.side_effect = abrir_formulario
        with patch.dict(os.environ, SISP_USUARIO="11111111111", OUTLOOK_CLIENT_ID=""):
            abrir_login_sisp(driver)
        driver.get.assert_called_once_with(URL_LOGIN)
        self.assertEqual(botao.click.call_count, 2)
        self.assertEqual(driver.current_window_handle, "login")
        campo.send_keys.assert_called_once_with("11111111111")

    def test_confirmar_fila_exige_portal_e_fila_visivel(self):
        driver = Mock(window_handles=["entrada"], current_window_handle="entrada")
        fila_visivel = Mock(side_effect=[False, True])
        def confirmar(_):
            driver.current_url = next(enderecos)
        enderecos = iter([f"https://{HOST_LOGIN}/realms/sisp/login-actions/authenticate",
                          f"https://{HOST_PORTAL}/portal/inicio", f"https://{HOST_PORTAL}/portal/pendentes"])
        with patch("builtins.input", side_effect=confirmar) as entrada:
            self.assertTrue(confirmar_fila(driver, "Pendentes", "coletar", fila_visivel))
        self.assertEqual(entrada.call_count, 3)
        self.assertEqual(fila_visivel.call_count, 2)

    def test_login_assistido_nao_preenche_formulario_em_outro_dominio(self):
        driver = Mock(window_handles=["entrada"], current_window_handle="entrada",
                      current_url="https://exemplo.invalid/realms/sisp/login-actions/authenticate")
        def verificar(funcao):
            self.assertIsNone(funcao(driver))
            raise TimeoutException()
        with patch("login_sisp.WebDriverWait") as aguardar, patch.dict(os.environ, SISP_USUARIO="11111111111"):
            aguardar.return_value.until.side_effect = verificar
            abrir_login_sisp(driver)
        driver.find_elements.assert_not_called()

    def test_confirmar_fila_pode_ser_cancelada(self):
        with patch("builtins.input", side_effect=KeyboardInterrupt):
            fila_visivel = Mock()
            self.assertFalse(confirmar_fila(Mock(), "Pendentes", "coletar", fila_visivel))
            fila_visivel.assert_not_called()

    def test_coleta_retoma_apenas_apos_encontrar_fila_no_portal(self):
        driver = Mock(window_handles=["portal"], current_window_handle="portal")
        fila_identificada = Mock(side_effect=[False, True])
        fila_manual = Mock()

        def aguardar(verificar):
            for endereco in (f"https://{HOST_LOGIN}/realms/sisp/login-actions/authenticate", URL_LOGIN,
                             f"https://{HOST_PORTAL}/portal/inicio"):
                driver.current_url = endereco
                self.assertFalse(verificar(driver))
            driver.current_url = f"https://{HOST_PORTAL}/portal/pendentes"
            return verificar(driver)

        with patch("login_sisp.WebDriverWait") as espera, patch("builtins.input") as entrada:
            espera.return_value.until.side_effect = aguardar
            self.assertTrue(aguardar_fila_coleta(driver, "Pendentes", fila_identificada, fila_manual))
        self.assertEqual(fila_identificada.call_count, 2)
        fila_manual.assert_not_called()
        entrada.assert_not_called()

    def test_coleta_permite_confirmacao_manual_apos_espera(self):
        driver = Mock(window_handles=["portal"], current_window_handle="portal",
                      current_url=f"https://{HOST_PORTAL}/portal/pendentes")
        fila_manual = Mock(return_value=True)
        with patch("login_sisp.WebDriverWait") as espera, patch("builtins.input") as entrada:
            espera.return_value.until.side_effect = TimeoutException()
            self.assertTrue(aguardar_fila_coleta(driver, "Pendentes", Mock(), fila_manual))
        entrada.assert_called_once()
        fila_manual.assert_called_once_with(driver)

    def test_cpf_no_govbr_aguardando_a_fila_sem_enviar_o_formulario(self):
        driver = Mock(window_handles=["navegador"], current_window_handle="navegador")
        campo = Mock()
        campo.get_attribute.return_value = ""
        driver.find_elements.return_value = [campo]

        def aguardar(verificar):
            driver.current_url = f"https://{HOST_GOV}.exemplo.invalid/login"
            self.assertFalse(verificar(driver))
            driver.find_elements.assert_not_called()
            driver.current_url = f"https://{HOST_GOV}/login"
            self.assertFalse(verificar(driver))
            self.assertFalse(verificar(driver))
            driver.current_url = f"https://{HOST_PORTAL}/portal/inicio"
            return verificar(driver)

        with patch.dict(os.environ, SISP_USUARIO="111.111.111-11"), patch("login_sisp.WebDriverWait") as espera:
            espera.return_value.until.side_effect = aguardar
            self.assertTrue(aguardar_fila_coleta(driver, "Pendentes", Mock(return_value=True), Mock()))
        campo.send_keys.assert_called_once_with("11111111111")
        campo.click.assert_not_called()

    def test_navega_pela_unidade_modulo_menu_e_aba_nessa_ordem(self):
        cliques = []

        def seletor(rotulo):
            opcao = Mock(text=rotulo)
            opcao.is_selected.side_effect = lambda: rotulo in cliques
            opcao.click.side_effect = lambda: cliques.append(rotulo)
            campo = Mock(tag_name="select")
            campo.get_dom_attribute.return_value = None
            campo.find_elements.return_value = [opcao]
            return campo

        unidade = seletor("PAPANDUVA - DPCº")
        modulo = seletor(MODULO_BO)
        menu = Mock(text="Adm. Despachos")
        menu.click.side_effect = lambda: cliques.append("menu")
        aba = Mock()
        aba.click.side_effect = lambda: cliques.append("aba")
        aba.get_attribute.side_effect = lambda nome: str(nome == "aria-selected" and "aba" in cliques).lower()

        def elementos(por, seletor):
            if seletor == "app-unidade-modulo select":
                return [unidade, modulo] if cliques else [unidade]
            if seletor == "aside app-menu .nav-link" and MODULO_BO in cliques:
                return [menu]
            if (por, seletor) == ABA_REGISTROS and "menu" in cliques:
                return [aba]
            return []

        driver = Mock(current_url=f"https://{HOST_PORTAL}/portal/inicio")
        driver.find_elements.side_effect = elementos
        navegar = navegacao_registros_desta_unidade("PAPANDUVA - DPC°")
        self.assertFalse(navegacao_registros_desta_unidade("Outra unidade")(driver))
        self.assertEqual(cliques, [])
        for _ in range(4):
            self.assertFalse(navegar(driver))
        self.assertTrue(navegar(driver))
        self.assertEqual(cliques, ["PAPANDUVA - DPCº", MODULO_BO, "menu", "aba"])
        self.assertTrue(registros_desta_unidade_ativos(driver, "PAPANDUVA - DPC°"))
        self.assertFalse(registros_desta_unidade_ativos(driver, "Outra unidade"))

    def test_recebidos_seleciona_filtro_e_usa_apenas_cartao_pendentes(self):
        driver = Mock()
        aba = Mock()
        aba.get_attribute.side_effect = {"aria-selected": "true", "aria-controls": "ENTRADA-panel"}.get
        radio = Mock()
        radio.is_selected.return_value = False
        rotulo = Mock()
        rotulo.click.side_effect = lambda: radio.is_selected.configure_mock(return_value=True)
        painel = Mock()
        resolvidos = Mock(text="Resolvidos (4981)")
        pendentes = Mock(text="Pendentes (1)")
        painel.find_elements.side_effect = lambda _, seletor: [resolvidos, pendentes] if seletor.startswith("h5") else []
        cartao, tabela, linha = Mock(), Mock(), Mock(text="BO fictício")
        pendentes.find_elements.return_value = [cartao]
        cartao.find_elements.return_value = [tabela]
        tabela.find_elements.return_value = [linha]
        elementos = {ABA_ENCAMINHAMENTOS: [aba], FILTRO_RECEBIDOS: [radio],
                     (By.CSS_SELECTOR, "label[for='entradaRecebidosOutraUnidade']"): [rotulo],
                     (By.ID, "ENTRADA-panel"): [painel]}
        driver.find_elements.side_effect = lambda *chave: elementos.get(chave, [])

        self.assertEqual(outras.encontrar_tabela_da_aba(driver, silent=True, espera=0), (None, None, []))
        painel.find_elements.assert_not_called()
        with patch("login_sisp._selecionar_opcao", return_value=True):
            navegar = navegacao_despachos("UNIDADE FICTÍCIA", ABA_ENCAMINHAMENTOS, selecionar_filtro_recebidos)
            self.assertFalse(navegar(driver))
            self.assertTrue(navegar(driver))
        rotulo.click.assert_called_once_with()
        self.assertEqual(outras.encontrar_tabela_da_aba(driver, espera=0), (cartao, tabela, [linha]))
        resolvidos.find_elements.assert_not_called()

    def test_as_duas_filas_reaproveitam_pdf_salvo_e_pulam_bo_com_texto(self):
        pdf = self.pasta / "bo.pdf"
        pdf.write_bytes(b"PDF de teste")
        numero = "1000/2026-BO-00001.2026.0000001"
        texto = "Texto integral fictício do boletim."
        driver = Mock()
        for modulo, buscador, celulas in (
            (desta, "encontrar_tabela_pendentes", [numero, "data", "fato"]),
            (outras, "encontrar_tabela_da_aba", ["EE", numero, "fato", "unidade A", "unidade B", "data"]),
        ):
            with self.subTest(fila=modulo.__name__), banco.abrir(self.db) as db:
                db.execute("INSERT OR REPLACE INTO bos(numero_bo, texto_completo, link_pdf) VALUES (?, '', ?)",
                           (numero, pdf.as_uri()))
            linha = Mock(text=" ".join(celulas))
            linha.find_elements.return_value = [Mock(text=valor) for valor in celulas]
            with patch.object(modulo, "DB_PATH", str(self.db)), \
                    patch.object(modulo, buscador, return_value=(Mock(), Mock(), [linha])), \
                    patch.object(modulo, "extrair_texto_pdf", return_value=texto) as extrair, \
                    patch.object(modulo, "clicar_seguro") as clicar:
                coletado = modulo.extrair_bo_por_indice(driver, 0, 1, set())
                self.assertEqual(coletado[3], texto)
                self.assertIsNone(modulo.extrair_bo_por_indice(driver, 0, 1, set()))
                extrair.assert_called_once_with(str(pdf))
                clicar.assert_not_called()

    def test_duas_coletas_nao_usam_o_mesmo_banco_ao_mesmo_tempo(self):
        with reservar_coleta(self.db) as primeira:
            self.assertTrue(primeira)
            with reservar_coleta(self.db) as segunda:
                self.assertFalse(segunda)
        with reservar_coleta(self.db) as nova:
            self.assertTrue(nova)

    def test_chrome_reusa_perfil_e_libera_o_uso_ao_encerrar(self):
        perfil = self.pasta / ".chrome-sisp"
        pasta_download = self.pasta / "pdfs"
        with patch("navegador_sisp.PERFIL_SISP", perfil), \
                patch("navegador_sisp.ChromeDriverManager") as instalador, \
                patch("navegador_sisp.webdriver.Chrome") as chrome:
            instalador.return_value.install.return_value = "chromedriver-ficticio"
            with self.assertRaisesRegex(RuntimeError, "interrupção fictícia"):
                with navegador_sisp(pasta_download) as driver:
                    with navegador_sisp() as concorrente:
                        self.assertIsNone(concorrente)
                    self.assertIs(driver, chrome.return_value)
                    raise RuntimeError("interrupção fictícia")
            chrome.return_value.quit.assert_called_once()
            with navegador_sisp() as outra_rodada:
                self.assertIsNotNone(outra_rodada)
            configuracoes = [chamada.kwargs["options"] for chamada in chrome.call_args_list]

        self.assertEqual([opcoes.arguments for opcoes in configuracoes], [[f"--user-data-dir={perfil}"]] * 2)
        self.assertEqual(configuracoes[0].experimental_options["prefs"]["download.default_directory"], str(pasta_download))
        self.assertEqual(chrome.return_value.quit.call_count, 2)

    def test_extracao_nas_duas_filas(self):
        pdf = self.pasta / "registro ficticio.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=240, height=320)
        pagina = writer.pages[0]
        fonte = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                  NameObject("/BaseFont"): NameObject("/Helvetica")})
        pagina[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): fonte})})
        texto = DecodedStreamObject()
        texto.set_data(b"BT /F1 12 Tf 10 20 Td (Registro integral ficticio) Tj ET")
        pagina[NameObject("/Contents")] = writer._add_object(texto)
        with pdf.open("wb") as arquivo:
            writer.write(arquivo)
        for raspador, numero in [(desta, "TESTE-A"), (outras, "TESTE-B")]:
            with patch.object(raspador, "DB_PATH", str(self.db)):
                integral = raspador.extrair_texto_pdf(str(pdf))
                self.assertIn("Registro integral ficticio", integral)
                if raspador is desta:
                    salvo = desta.inserir_bo_no_banco(numero, "", "Teste", integral, str(pdf))
                else:
                    salvo = outras.inserir_bo_no_banco(numero, "", "Unidade", "Teste", "", integral, str(pdf))
                self.assertTrue(salvo)
            with banco.abrir(self.db) as db:
                bo = db.execute("SELECT * FROM bos WHERE numero_bo=?", (numero,)).fetchone()
                self.assertEqual(bo["texto_completo"], integral.strip())
                self.assertEqual(bo["link_pdf"], pdf.as_uri())


if __name__ == "__main__":
    unittest.main()
