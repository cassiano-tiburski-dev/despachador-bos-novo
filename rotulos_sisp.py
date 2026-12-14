import re

FILAS_REMESSA = {
    "registros": "Registros desta Unidade",
    "recebidos": "Encaminhamentos → Recebidos de outra unidade",
}


def normalizar_rotulo(texto):
    return " ".join(texto.casefold().replace("º", "°").split())


def normalizar_cpf(cpf):
    cpf = cpf.strip()
    if re.fullmatch(r"[0-9]{11}|[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}", cpf):
        return re.sub(r"[^0-9]", "", cpf)
    return ""
