import re

SECAO_FATO = re.compile(r"^[ \t]*FATO[ \t]*$", re.IGNORECASE | re.MULTILINE)
FIM_FATO = re.compile(r"^[ \t]*(?:ENVOLVIDOS|RELATOS?|NARRATIVA|OBJETOS|HIST[ÓO]RICO)\b", re.IGNORECASE | re.MULTILINE)
CAMPO_FATO = re.compile(
    r"^[ \t]*(LOCAL[ \t]+(?:DO[ \t]+FATO|DA[ \t]+OCORR[ÊE]NCIA)|FATOS?[ \t]+COMUNICADOS?"
    r"|TIPIFICA[ÇC][ÃA]O(?:[ \t]+ORIGINAL)?|NATUREZA(?:[ \t]+DO[ \t]+FATO)?"
    r"|DATA[ \t]+(?:E[ \t]+HORA[ \t]+)?DO[ \t]+FATO|CEP|COORDENADAS)[ \t]*:",
    re.IGNORECASE | re.MULTILINE,
)


def campos_originais(texto, natureza):
    """Lê os campos rotulados na seção FATO dos PDFs do SISP."""
    trecho = texto or ""
    inicio = SECAO_FATO.search(trecho)
    if inicio:
        trecho = trecho[inicio.end():]
    trecho = FIM_FATO.split(trecho, maxsplit=1)[0]
    resultado = {}
    rotulos = list(CAMPO_FATO.finditer(trecho))
    for i, rotulo in enumerate(rotulos):
        nome = rotulo[1].upper()
        if nome.startswith(("LOCAL", "FATO", "TIPIFICA", "NATUREZA")):
            fim = rotulos[i + 1].start() if i + 1 < len(rotulos) else len(trecho)
            valor = " ".join(trecho[rotulo.end():fim].split())
            if valor:
                campo = "local_bo" if nome.startswith("LOCAL") else "tipificacao_bo"
                resultado.setdefault(campo, valor)
    return {"local_bo": resultado.get("local_bo", ""), "tipificacao_bo": resultado.get("tipificacao_bo", natureza or "")}
