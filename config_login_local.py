import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from rotulos_sisp import normalizar_cpf

ARQUIVO_LOGIN = Path(__file__).resolve().with_name("config_login.local.json")


def ler_config_login():
    try:
        salvos = json.loads(ARQUIVO_LOGIN.read_text(encoding="utf-8"))
    except FileNotFoundError:
        salvos = {}
    except ValueError as exc:
        raise ValueError("O arquivo local de configuração do login está inválido.") from exc
    if not isinstance(salvos, dict) or any(not isinstance(v, str) for v in salvos.values()):
        raise ValueError("O arquivo local de configuração do login está inválido.")
    return {
        "cpf": salvos.get("cpf", os.getenv("SISP_USUARIO", "")),
        "outlook_client_id": salvos.get("outlook_client_id", os.getenv("OUTLOOK_CLIENT_ID", "")),
        "google_client_id": salvos.get("google_client_id", os.getenv("GOOGLE_CLIENT_ID", "")),
        "google_client_secret": salvos.get("google_client_secret", os.getenv("GOOGLE_CLIENT_SECRET", "")),
    }


def _ler_salvos_brutos():
    try:
        salvos = json.loads(ARQUIVO_LOGIN.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        return {}
    return salvos if isinstance(salvos, dict) else {}


def salvar_config_login(
    cpf=None,
    outlook_client_id=None,
    *,
    google_client_id=None,
    google_client_secret=None,
):
    atuais = _ler_salvos_brutos()

    cpf_final = atuais.get("cpf", "") if cpf is None else cpf.strip()
    cpf_normalizado = normalizar_cpf(cpf_final)
    if cpf_final and not cpf_normalizado:
        raise ValueError("Informe o CPF com 11 dígitos.")

    outlook_final = atuais.get("outlook_client_id", "") if outlook_client_id is None else outlook_client_id.strip()
    if outlook_final:
        try:
            outlook_final = str(UUID(outlook_final))
        except ValueError as exc:
            raise ValueError("Informe um ID de aplicativo válido do Microsoft Entra.") from exc

    g_id_final = atuais.get("google_client_id", "") if google_client_id is None else google_client_id.strip()
    g_secret_final = (
        atuais.get("google_client_secret", "") if google_client_secret is None else google_client_secret.strip()
    )
    if g_id_final and ".apps.googleusercontent.com" not in g_id_final:
        raise ValueError("Informe um Client ID válido do Google (terminado em .apps.googleusercontent.com).")
    if bool(g_id_final) != bool(g_secret_final):
        raise ValueError("Informe tanto o Client ID quanto o Client Secret do Google.")

    dados = {"cpf": cpf_normalizado or "", "outlook_client_id": outlook_final}
    if g_id_final:
        dados["google_client_id"] = g_id_final
        dados["google_client_secret"] = g_secret_final

    temporario = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=ARQUIVO_LOGIN.parent,
                                prefix="config_login.local.", suffix=".tmp", delete=False) as arquivo:
            temporario = Path(arquivo.name)
            json.dump(dados, arquivo, indent=2)
            arquivo.write("\n")
        temporario.replace(ARQUIVO_LOGIN)
    finally:
        if temporario is not None:
            temporario.unlink(missing_ok=True)
