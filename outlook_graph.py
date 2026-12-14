from datetime import datetime, timedelta, timezone
import re
import time
from uuid import UUID

import requests

ASSUNTO_TESTE = "Teste Graph 8421"
ASSUNTO_SISP = "Código de acesso para login em SISP"
REMETENTE_SISP = "nao-responda@ciasc.sc.gov.br"
URL_MENSAGENS = "https://graph.microsoft.com/v1.0/me/messages"
AUTORIDADE_MICROSOFT = "https://login.microsoftonline.com/consumers"
TOLERANCIA_RELOGIO = timedelta(seconds=5)
_PADRAO_TAGS = re.compile(r"<[^>]+>")
_PADRAO_CODIGO_SISP = re.compile(r"use\s+o\s+c[oó]digo\s+(\d{6})\b", re.IGNORECASE)


def _validar_client_id(client_id: str) -> str:
    try:
        return str(UUID(client_id.strip()))
    except ValueError:
        raise ValueError("Informe a ID do aplicativo (cliente) do Microsoft Entra.") from None


def _adquirir_token(client_id: str, scopes: list[str], *, prompt: str | None = "select_account") -> str:
    client_id = _validar_client_id(client_id)

    try:
        from msal import PublicClientApplication
    except ImportError:
        raise RuntimeError("Instale as dependências de requirements.txt no ambiente do Despachador.") from None

    opcoes = {"scopes": scopes, "timeout": 120}
    if prompt is not None:
        opcoes["prompt"] = prompt

    try:
        app = PublicClientApplication(
            client_id, authority=AUTORIDADE_MICROSOFT, exclude_scopes=["offline_access"]
        )
        autorizacao = app.acquire_token_interactive(**opcoes)
    except requests.RequestException:
        raise RuntimeError("Falha de conexão com a Microsoft. Confira a rede e tente novamente.") from None
    except (OSError, RuntimeError, ValueError):
        raise RuntimeError("O login da Microsoft não foi concluído. Confira o navegador e tente novamente.") from None

    token = autorizacao.get("access_token")
    if not token:
        raise RuntimeError(
            "A autorização da Microsoft não foi concluída. Confira a conta, a ID do aplicativo e o retorno http://localhost."
        )
    return token


def _parse_data_graph(valor: str) -> datetime:
    recebida = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    if recebida.tzinfo is None:
        raise ValueError
    return recebida.astimezone(timezone.utc)


def extrair_codigo_sisp(texto: str) -> str | None:
    """Extrai o código numérico de 6 dígitos da mensagem oficial do Acesso.SC / SISP."""
    if not texto:
        return None
    limpo = _PADRAO_TAGS.sub(" ", texto)
    limpo = re.sub(r"\s+", " ", limpo)
    if "sisp" not in limpo.casefold():
        return None
    encontrado = _PADRAO_CODIGO_SISP.search(limpo)
    return encontrado.group(1) if encontrado else None


def obter_token_leitura_email(client_id: str) -> str:
    """Obtém token em memória com permissão delegada Mail.Read para esta tentativa."""
    return _adquirir_token(client_id, ["Mail.Read"], prompt=None)


def buscar_codigo_sisp(
    token: str,
    a_partir_de: datetime,
    *,
    timeout: int = 90,
    intervalo: float = 3.0,
) -> str | None:
    """Consulta periodicamente o código de uso único do SISP recebido após a solicitação."""
    if a_partir_de.tzinfo is None:
        raise ValueError("a_partir_de deve conter fuso horário.")
    limite_data = a_partir_de.astimezone(timezone.utc) - TOLERANCIA_RELOGIO
    prazo = time.monotonic() + timeout
    cabecalhos = {
        "Authorization": f"Bearer {token}",
        "Prefer": 'outlook.body-content-type="text"',
    }
    parametros = {
        "$select": "subject,from,receivedDateTime,bodyPreview,body",
        "$orderby": "receivedDateTime desc",
        "$top": 5,
    }

    while True:
        try:
            resposta = requests.get(
                URL_MENSAGENS,
                headers=cabecalhos,
                params=parametros,
                timeout=15,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise RuntimeError("Falha de conexão com o Microsoft Graph. Tente novamente.") from None

        if resposta.status_code in (401, 403):
            raise RuntimeError("O Microsoft Graph recusou o acesso. Confira o consentimento para Mail.Read.")
        if resposta.status_code != 200:
            raise RuntimeError(f"O Microsoft Graph retornou HTTP {resposta.status_code}. Tente novamente.")

        try:
            mensagens = resposta.json()["value"]
            if not isinstance(mensagens, list):
                raise TypeError
        except (AttributeError, KeyError, TypeError, ValueError):
            raise RuntimeError("O Microsoft Graph retornou dados inesperados ao buscar o código do SISP.") from None

        for mensagem in mensagens:
            try:
                remetente = mensagem["from"]["emailAddress"]["address"].strip().casefold()
                assunto = (mensagem.get("subject") or "").strip()
                recebida = _parse_data_graph(mensagem["receivedDateTime"])
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            if remetente != REMETENTE_SISP or assunto != ASSUNTO_SISP or recebida < limite_data:
                continue
            corpo = ""
            if isinstance(mensagem.get("body"), dict):
                corpo = mensagem["body"].get("content") or ""
            codigo = extrair_codigo_sisp(corpo) or extrair_codigo_sisp(mensagem.get("bodyPreview") or "")
            if codigo:
                return codigo

        restante = prazo - time.monotonic()
        if restante <= 0:
            return None
        time.sleep(min(intervalo, restante))


def testar_outlook(client_id: str) -> datetime | None:
    """Consulta a data da mensagem de teste com autorização delegada do usuário."""
    token = _adquirir_token(client_id, ["Mail.ReadBasic"], prompt="select_account")

    try:
        resposta = requests.get(
            URL_MENSAGENS,
            headers={"Authorization": f"Bearer {token}"},
            params={"$filter": f"subject eq '{ASSUNTO_TESTE}'", "$select": "subject,receivedDateTime", "$top": 1},
            timeout=15,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise RuntimeError("Falha de conexão com o Microsoft Graph. Tente novamente.") from None

    if resposta.status_code in (401, 403):
        raise RuntimeError("O Microsoft Graph recusou o acesso. Confira o consentimento para Mail.ReadBasic.")
    if resposta.status_code != 200:
        raise RuntimeError(f"O Microsoft Graph retornou HTTP {resposta.status_code}. Tente novamente.")

    try:
        mensagens = resposta.json()["value"]
        if not isinstance(mensagens, list):
            raise TypeError
        for mensagem in mensagens:
            if mensagem["subject"] == ASSUNTO_TESTE:
                return _parse_data_graph(mensagem["receivedDateTime"])
    except (AttributeError, KeyError, TypeError, ValueError):
        raise RuntimeError("O Microsoft Graph retornou dados inesperados no teste.") from None
    return None
