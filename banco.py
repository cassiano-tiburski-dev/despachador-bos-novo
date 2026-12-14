import json
import sqlite3
import re
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path

from jsonschema import validate

from campos_bo import campos_originais
from motor_codex import ANALISE, PROPOSTA, instrucoes_analise, skill
from rotulos_sisp import normalizar_rotulo

NOTAS = [k for k in ANALISE["properties"] if k.startswith("score_")]
TIPOS = [ANALISE["properties"][f"tipo_despacho_{i}"]["enum"][0] for i in range(1, 4)]
CAMPOS_IA = {k: ("texto_resumido" if k == "resumo" else k) for k in ANALISE["properties"]}
PENDENTE = """trim(coalesce(texto_completo,'')) != ''
              AND trim(coalesce(texto_resumido,'')) = ''
              AND trim(coalesce(decisao_bo,'')) = ''
              AND despacho_aprovado IS NULL
              AND coalesce(nullif(status_envio_sisp,''),'PENDENTE') = 'PENDENTE'
              AND coalesce(despacho_1,'') || coalesce(despacho_2,'') || coalesce(despacho_3,'') = ''"""
PRONTO_PARA_REMESSA = """status_envio_sisp = 'PRONTO_PARA_ENVIAR'
                        AND despacho_aprovado IN (1, 2, 3)
                        AND coalesce(decisao_bo, '') != ''"""
STATUS_PROTEGIDOS_EXCLUSAO = ("EM_ENVIO", "CONFERIR_SISP", "ENVIADO", "DESPACHADO_MANUALMENTE")
UNIDADES_INICIAIS = ("MAFRA - DPCAMI", "MAFRA - DRP - 09", "PAPANDUVA - DPC°")


@contextmanager
def abrir(caminho):
    with closing(sqlite3.connect(caminho, timeout=15)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            yield conn


def caminho_banco_unidade(base, unidade):
    chave = normalizar_rotulo(unidade)
    legivel = re.sub(r"[^a-z0-9]+", "-", chave).strip("-")[:48] or "unidade"
    codigo = sha256(chave.encode()).hexdigest()[:16]
    return base.parent / f"{base.stem}_unidades" / f"{legivel}-{codigo}" / "bos.db"


def excluir_bos(db, selecionados):
    marcadores = ", ".join("?" for _ in STATUS_PROTEGIDOS_EXCLUSAO)
    excluidos = db.executemany(
        f"""DELETE FROM bos WHERE id=? AND numero_bo=? AND revisao=?
            AND coalesce(status_envio_sisp, '') NOT IN ({marcadores})""",
        ((*bo, *STATUS_PROTEGIDOS_EXCLUSAO) for bo in selecionados),
    ).rowcount
    if excluidos != len(selecionados):
        raise ValueError("A seleção mudou. Confira os BOs antes de confirmar a exclusão novamente.")
    return excluidos


def iniciar(caminho, *, somente_bos=False):
    Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    with abrir(caminho) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS bos (id INTEGER PRIMARY KEY, numero_bo TEXT UNIQUE NOT NULL)")
        colunas = {v: ("INTEGER" if k in NOTAS else "TEXT") for k, v in CAMPOS_IA.items()}
        colunas.update(dict.fromkeys(("texto_completo", "data_hora", "natureza", "link_pdf",
                                      "classe_prioridade", "decisao_bo", "destinatario",
                                      "status_envio_sisp", "erro_envio", "registro_relacionado",
                                      "procedimento_policial_relacionado"), "TEXT"))
        colunas.update(dict.fromkeys(("score_total", "despacho_aprovado", "versao_skill"), "INTEGER"))
        colunas["revisao"] = "INTEGER NOT NULL DEFAULT 0"
        _completar_tabela(db, "bos", colunas)
        if somente_bos:
            return
        primeira_lista = not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='destinatarios'").fetchone()
        db.execute("CREATE TABLE IF NOT EXISTS destinatarios (id INTEGER PRIMARY KEY)")
        _completar_tabela(db, "destinatarios", dict.fromkeys(("nome_exibicao", "codigo_sisp", "cargo", "cpf"), "TEXT"))
        if primeira_lista:
            db.executemany("INSERT INTO destinatarios(nome_exibicao,codigo_sisp,cargo,cpf) VALUES(?,?,?,'')", [
                ("Escrivão - Plantão", "ESCRIVAO_PLANTAO", "Escrivão"),
                ("Agente - Plantão", "AGENTE_PLANTAO", "Agente"),
                ("Escrivão - Inquéritos", "ESCRIVAO_INQ", "Escrivão"),
                ("Agente - Investigações", "AGENTE_INVEST", "Agente"),
                ("Estagiário", "ESTAGIARIO", "Estagiário"),
            ])
        primeira_lista_unidades = not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='unidades_sisp'"
        ).fetchone()
        db.execute("CREATE TABLE IF NOT EXISTS unidades_sisp (chave TEXT PRIMARY KEY NOT NULL, nome TEXT NOT NULL)")
        if primeira_lista_unidades:
            for nome in UNIDADES_INICIAIS:
                cadastrar_unidade(db, nome)
        db.execute("""CREATE TABLE IF NOT EXISTS versoes_skill
                   (id INTEGER PRIMARY KEY, base TEXT NOT NULL, orientacoes TEXT NOT NULL,
                    origem TEXT NOT NULL, criada_em TEXT DEFAULT CURRENT_TIMESTAMP)""")
        _completar_tabela(db, "versoes_skill", {"base_projeto": "TEXT"})
        db.execute("UPDATE versoes_skill SET base_projeto=base WHERE base_projeto IS NULL")
        base = skill("analisar-bo")
        vigente = versao_atual(db)
        base_editada = vigente and vigente["base"] != vigente["base_projeto"]
        if not base_editada and not db.execute("SELECT 1 FROM versoes_skill WHERE base_projeto=?", (base,)).fetchone():
            orientacoes = vigente["orientacoes"] if vigente else ""
            origem = "Atualização da skill do projeto" if vigente else "Versão inicial da skill do projeto"
            db.execute("INSERT INTO versoes_skill(base, orientacoes, origem, base_projeto) VALUES(?,?,?,?)",
                       (base, orientacoes, origem, base))
        db.execute("""CREATE TABLE IF NOT EXISTS melhorias
                   (id INTEGER PRIMARY KEY, autor TEXT NOT NULL, pedido TEXT NOT NULL,
                    versao_base INTEGER, proposta TEXT, publicada INTEGER,
                    criada_em TEXT DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("""CREATE TABLE IF NOT EXISTS bos_anteriores_atribuidos
                   (numero_bo TEXT PRIMARY KEY NOT NULL, unidade TEXT NOT NULL)""")


def _completar_tabela(db, tabela, tipos):
    existentes = {r["name"] for r in db.execute(f"PRAGMA table_info({tabela})")}
    for nome, tipo in tipos.items():
        if nome not in existentes:
            db.execute(f"ALTER TABLE {tabela} ADD COLUMN {nome} {tipo}")


def listar_unidades(db):
    return [r["nome"] for r in db.execute("SELECT nome FROM unidades_sisp ORDER BY nome COLLATE NOCASE")]


def cadastrar_unidade(db, nome):
    nome = " ".join(nome.split())
    if not nome:
        raise ValueError("Informe o nome da unidade como aparece no SISP.")
    insercao = db.execute(
        "INSERT INTO unidades_sisp (chave, nome) VALUES (?, ?) ON CONFLICT(chave) DO NOTHING",
        (normalizar_rotulo(nome), nome),
    )
    if not insercao.rowcount:
        raise ValueError("Essa unidade já está cadastrada.")


def remover_unidade(db, nome):
    db.execute("DELETE FROM unidades_sisp WHERE chave=?", (normalizar_rotulo(nome),))


def listar_bos_anteriores(db):
    return db.execute("""SELECT b.numero_bo, b.unidade, b.data_hora, b.status_envio_sisp
                         FROM bos b LEFT JOIN bos_anteriores_atribuidos a USING (numero_bo)
                         WHERE a.numero_bo IS NULL ORDER BY b.id DESC""").fetchall()


def atribuir_bos_anteriores(base, unidade, numeros):
    destino = caminho_banco_unidade(base, unidade)
    iniciar(destino, somente_bos=True)
    with abrir(base) as db:
        db.execute("ATTACH DATABASE ? AS unidade_db", (str(destino),))
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM unidades_sisp WHERE chave=?", (normalizar_rotulo(unidade),)).fetchone():
            raise ValueError("Selecione uma unidade de destino cadastrada.")
        origem = {r["name"] for r in db.execute("PRAGMA main.table_info(bos)")}
        campos = [r["name"] for r in db.execute("PRAGMA unidade_db.table_info(bos)")
                  if r["name"] != "id" and r["name"] in origem]
        colunas = ", ".join('"' + campo.replace('"', '""') + '"' for campo in campos)
        for numero in numeros:
            if db.execute("SELECT 1 FROM unidade_db.bos WHERE numero_bo=?", (numero,)).fetchone():
                raise ValueError(f"O BO {numero} já existe no banco de {unidade}.")
            copia = db.execute(f"""INSERT INTO unidade_db.bos ({colunas}) SELECT {colunas} FROM main.bos b
                                  WHERE numero_bo=? AND coalesce(status_envio_sisp, '') != 'EM_ENVIO'
                                  AND NOT EXISTS (SELECT 1 FROM bos_anteriores_atribuidos a
                                                  WHERE a.numero_bo=b.numero_bo)""", (numero,))
            if not copia.rowcount:
                raise ValueError(f"O BO {numero} já foi atribuído ou está indisponível para atribuição.")
            db.execute("INSERT INTO bos_anteriores_atribuidos (numero_bo, unidade) VALUES (?, ?)", (numero, unidade))


def versao_atual(db):
    return db.execute("SELECT * FROM versoes_skill ORDER BY id DESC LIMIT 1").fetchone()


def prioridade(total):
    for limite, classe in [(4000, "ALTÍSSIMA"), (2500, "ALTA"), (1500, "MÉDIA")]:
        if total >= limite:
            return classe
    return "BAIXA"


def analisar(db, bo, consultar, *, versao=None):
    if versao is None:
        versao = versao_atual(db)
    entrada = {k: bo[k] for k in ("numero_bo", "natureza", "municipio", "unidade", "texto_completo")}
    entrada.update(campos_originais(bo["texto_completo"], bo["natureza"]))
    dados = consultar(instrucoes_analise(versao), entrada, ANALISE)
    validate(dados, ANALISE)
    minutas = [" ".join(dados[f"despacho_{i}"].split()) for i in range(1, 4)]
    if not all(minutas) or len({minuta.casefold() for minuta in minutas}) != len(minutas):
        raise ValueError("A análise deve trazer três minutas distintas e preenchidas.")
    regra_aberturas = re.search(r"^Aberturas de despacho_3: (.+)$", versao["base"], flags=re.MULTILINE)
    aberturas = tuple(re.findall(r"`([^`\r\n]+)`", regra_aberturas[1])) if regra_aberturas else ()
    if aberturas and not minutas[2].startswith(aberturas):
        raise ValueError("A terceira minuta deve começar pela ordem prevista nas instruções vigentes.")
    avaliacoes = [dados[f"avaliacao_minuta_{i}"] for i in range(1, 4)]
    if any(avaliacao != "inadequada" for avaliacao in avaliacoes) and avaliacoes.count("sugerida") != 1:
        raise ValueError("A análise deve indicar uma única opção sugerida quando houver minuta cabível.")
    if not dados["resumo"].strip():
        raise ValueError("Resumo vazio.")
    valores = {col: dados[k] for k, col in CAMPOS_IA.items()}
    for campo in ("municipio", "unidade"):
        if not valores[campo].strip():
            valores[campo] = bo[campo]
    total = sum(dados[k] for k in NOTAS)
    valores.update(score_total=total, classe_prioridade=prioridade(total), versao_skill=versao["id"])
    campos = ", ".join(f"{k}=?" for k in valores)
    atualizados = db.execute(f"""UPDATE bos SET {campos}, revisao=revisao+1
                WHERE id=? AND revisao=? AND texto_completo=? AND {PENDENTE}""",
                (*valores.values(), bo["id"], bo["revisao"], bo["texto_completo"])).rowcount
    if not atualizados:
        raise ValueError("O BO mudou durante a análise. Recarregue a ficha.")


def proposta_em_trechos(versao, proposta):
    if "alteracoes" in proposta:
        return proposta
    return {
        "justificativa": proposta.get("justificativa") or "Proposta registrada no formato anterior.",
        "alteracoes": [{"alvo": "orientacoes", "trecho_atual": versao["orientacoes"],
                        "trecho_proposto": proposta["orientacoes"]}],
    }


def aplicar_alteracoes(versao, proposta):
    validate(proposta, PROPOSTA)
    resultado = {}
    for alvo in ("base", "orientacoes"):
        texto = versao[alvo]
        substituicoes = []
        acrescimo = None
        for mudanca in proposta["alteracoes"]:
            if mudanca["alvo"] != alvo:
                continue
            antes, depois = mudanca["trecho_atual"], mudanca["trecho_proposto"]
            if antes == depois:
                continue
            if not antes:
                if alvo != "orientacoes" or acrescimo is not None:
                    raise ValueError("Use um trecho do texto vigente para localizar cada alteração.")
                acrescimo = depois.strip()
                continue
            inicio = texto.find(antes)
            if inicio == -1 or texto.find(antes, inicio + 1) != -1:
                raise ValueError("Um trecho atual precisa aparecer exatamente uma vez nas instruções vigentes.")
            substituicoes.append((inicio, inicio + len(antes), depois))
        limite = len(texto)
        for inicio, fim, depois in sorted(substituicoes, reverse=True):
            if fim > limite:
                raise ValueError("A proposta contém trechos sobrepostos. Prepare um trecho único para essa mudança.")
            texto = texto[:inicio] + depois + texto[fim:]
            limite = inicio
        resultado[alvo] = "\n\n".join(parte for parte in (texto.strip(), acrescimo) if parte)
    if not resultado["base"]:
        raise ValueError("Mantenha o texto da skill de análise ao revisar suas regras.")
    return resultado


def salvar_proposta(db, pedido_id, versao_base, proposta_anterior, proposta):
    db.execute("BEGIN IMMEDIATE")
    vigente = versao_atual(db)
    if vigente["id"] != versao_base:
        raise ValueError("As instruções mudaram. Prepare a proposta com a versão vigente.")
    aplicar_alteracoes(vigente, proposta)
    atualizados = db.execute("""UPDATE melhorias SET proposta=?, versao_base=?
        WHERE id=? AND publicada IS NULL AND proposta IS ?""",
        (json.dumps(proposta, ensure_ascii=False), versao_base, pedido_id, proposta_anterior)).rowcount
    if not atualizados:
        raise ValueError("A proposta mudou em outra sessão. Recarregue o pedido.")


def publicar(db, pedido_id, proposta_revisada):
    db.execute("BEGIN IMMEDIATE")
    pedido = db.execute("SELECT * FROM melhorias WHERE id=?", (pedido_id,)).fetchone()
    vigente = versao_atual(db)
    if (not pedido or pedido["publicada"] or not pedido["proposta"]
            or pedido["proposta"] != proposta_revisada or pedido["versao_base"] != vigente["id"]):
        raise ValueError("A versão vigente mudou ou a proposta já foi publicada. Atualize a proposta.")
    proposta = proposta_em_trechos(vigente, json.loads(pedido["proposta"]))
    revisada = aplicar_alteracoes(vigente, proposta)
    if all(revisada[campo] == vigente[campo] for campo in revisada):
        raise ValueError("A proposta precisa ter pelo menos uma mudança para publicar.")
    nova = db.execute("INSERT INTO versoes_skill(base,orientacoes,origem,base_projeto) VALUES(?,?,?,?)",
                      (revisada["base"], revisada["orientacoes"], f"Pedido {pedido_id}",
                       vigente["base_projeto"])).lastrowid
    db.execute("UPDATE melhorias SET publicada=? WHERE id=?", (nova, pedido_id))
