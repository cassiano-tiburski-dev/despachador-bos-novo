import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from jsonschema import validate

BASE = Path(__file__).resolve().parent
ANALISE = json.loads((BASE / "contratos/analise.json").read_text(encoding="utf-8"))
PROPOSTA = {
    "type": "object",
    "properties": {
        "alteracoes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "alvo": {"type": "string", "enum": ["base", "orientacoes"]},
                    "trecho_atual": {"type": "string"},
                    "trecho_proposto": {"type": "string"},
                },
                "required": ["alvo", "trecho_atual", "trecho_proposto"],
                "additionalProperties": False,
            },
        },
        "justificativa": {"type": "string", "minLength": 1},
    },
    "required": ["alteracoes", "justificativa"],
    "additionalProperties": False,
}


def skill(nome):
    pasta = BASE / "skills" / nome
    arquivos = [pasta / "SKILL.md", *sorted((pasta / "references").glob("*.md"))]
    return "\n\n".join(arquivo.read_text(encoding="utf-8").strip() for arquivo in arquivos)


def instrucoes_analise(versao):
    return (
        f"{versao['base']}\n\n## Orientações complementares publicadas\n\n"
        f"{versao['orientacoes']}\n\n"
        "Siga as regras canônicas desta versão publicada. Em caso de conflito, elas prevalecem sobre as orientações "
        "complementares. Entregue as três minutas nos campos e tipos fixos do contrato e avalie a adequação em separado."
    )


def localizar_codex():
    local = os.environ.get("LOCALAPPDATA")
    if os.name == "nt" and local:
        instalado = Path(local) / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe"
        if instalado.is_file():
            return str(instalado)
    return shutil.which("codex.exe") or shutil.which("codex")


def consultar(instrucoes, entrada, esquema):
    executavel = localizar_codex()
    if not executavel:
        raise RuntimeError("O Despachador não encontrou o Codex CLI. Instale-o no Windows e reabra o Despachador.")
    ambiente = {k: v for k, v in os.environ.items()
                if not k.upper().startswith(("SISP_", "BOS_", "OPENAI_API_KEY", "GOOGLE_API_KEY"))}
    with tempfile.TemporaryDirectory() as pasta:
        contrato = Path(pasta) / "contrato.json"
        saida = Path(pasta) / "resposta.json"
        contrato.write_text(json.dumps(esquema), encoding="utf-8")
        comando = [executavel, "exec", "--ignore-user-config", "--ephemeral",
                   "--skip-git-repo-check", "--sandbox", "read-only", "--disable", "apps",
                   "--disable", "shell_tool", "-c", 'web_search="disabled"',
                   "--output-schema", str(contrato), "-o", str(saida), "-"]
        prompt = (instrucoes + "\nUse somente a entrada abaixo. Responda conforme o contrato, "
                  "sem executar ferramentas.\n" + json.dumps(entrada, ensure_ascii=False))
        try:
            processo = subprocess.run(comando, input=prompt.encode("utf-8"), cwd=pasta,
                                      env=ambiente, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, timeout=600)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("O Codex excedeu dez minutos nesta solicitação.") from exc
        if processo.returncode or not saida.exists():
            raise RuntimeError(f"O Codex não concluiu a solicitação (código {processo.returncode}). "
                               "Confira codex login status, a conexão e a versão do CLI.")
        dados = json.loads(saida.read_text(encoding="utf-8-sig"))
        validate(dados, esquema)
        return dados
