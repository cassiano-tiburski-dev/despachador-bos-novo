# Despachador de BOs com Codex

## De onde partir

A fonte primária da análise será `bos.texto_completo` no SQLite. Os dois raspadores do projeto vizinho baixam o PDF com Selenium e usam `PyPDF2.PdfReader` e `page.extract_text()` página por página. Eles guardam o endereço do original em `link_pdf`, conferem a gravação do texto e consultam registros já conhecidos. O PDF continua disponível para conferência. Um PDF digitalizado que produza texto vazio fica pendente de extração. OCR é uma decisão posterior.

| Etapa | O que existe em `../raspador_sisp_GIT2` | Desenho da nova versão |
|---|---|---|
| Obter BOs | `raspador_sisp_desta_un.py` e `raspador_sisp_outras_un.py`, com navegação pelas duas filas e controle por número | Reutilizar os fluxos do SISP e configurar explicitamente o banco e a pasta de PDFs da nova versão. |
| Processar pendentes | `app.py` procura texto integral com resumo vazio e chama Gemini ou OpenAI. O esquema do código e os prompts editáveis são fontes distintas. | O aplicativo seleciona cada BO, entrega o texto ao Codex e valida a resposta antes de gravar. Uma execução recebe somente os dados daquele BO como entrada. Usar um único contrato para a saída da IA. |
| Triar | Dados do fato e do registro, envolvidos, manifestação, medidas protetivas, vínculos, indícios e confiança por campo | Preservar os campos do painel. Distinguir informação expressa, relato atribuído, inferência e lacuna. Indicar a passagem que sustenta uma conclusão relevante para facilitar a revisão. |
| Priorizar | Seis notas de 0 a 1000, soma e classe calculadas em Python | Manter as seis dimensões e a revisão manual. Somar no aplicativo. Faixas iniciais de compatibilidade: baixa abaixo de 1500, média a partir de 1500, alta a partir de 2500, altíssima a partir de 4000. |
| Despachar | Três alternativas editáveis, aprovação, situação do BO, destinatário facultativo e status de envio | Apresentar procedimento formal, diligências preliminares e sobrestamento/arquivamento como minutas. A decisão e a versão do texto a remeter pertencem ao delegado. |
| Operar a fila | Busca, exibição de decididos, exclusão confirmada, abertura do PDF, cadastro de destinatários e limite por rodada | Preservar os controles da equipe. Usar banco próprio por padrão. Para homologar dados antigos, trabalhar sobre cópia consistente do SQLite e conferir os vínculos com os PDFs. |
| Remeter | `enviador_sisp.py` seleciona prontos com opção aprovada e decisão preenchida, salva no SISP e marca resolvido. Em alguns erros após salvar, mantém o item pronto. | Reservar o item antes da operação externa. Uma interrupção após iniciar o envio exige conferência no SISP antes de liberar nova tentativa. |

## Como organizar as instruções

A referência inicial é o arquivo de prompts de 28/05/2026 e o contrato efetivamente gravado por `app.py`. Configurações salvas no banco de uma instalação podem divergir desse arquivo. Na homologação, comparar as orientações em uso com a versão inicial das skills.

Uma skill de análise recebe o boletim integral e devolve os campos, notas e três minutas numa única leitura. Uma segunda skill trabalha exclusivamente com pedidos de melhoria. O campo **Sugerir melhoria** registra o comportamento observado, o resultado desejado e a regra a ajustar. Por exemplo, “quando constar apenas orientação para procurar a delegacia, diferenciar essa orientação de um requerimento formal de MPU”.

Cada pedido gera uma proposta de redação e um caso fictício de teste. O responsável revisa a mudança e o alcance antes de publicá-la. Associar a versão usada a cada análise, manter o histórico e permitir restaurar uma versão anterior para análises futuras. Uma edição de despacho individual vale para o respectivo BO.

## Sequência de entrega e aceite

1. **Protótipo local.** Usar banco próprio, contratos estruturados, skills do projeto e Codex CLI autenticado. Exercitar o fluxo com BO fictício, inclusive campos ausentes. Conferir que processar duas vezes preserva a análise e que nenhum processamento gera remessa por si só.
2. **Paridade e instruções.** Conferir lado a lado os campos, as notas, as três minutas, a busca, a aprovação e o destinatário. Avaliar casos de relato contraditório, registro relacionado, texto vazio e medida protetiva apenas mencionada. Registrar divergências como pedidos de melhoria.
3. **Piloto de revisão.** Submeter um pedido, verificar a mudança proposta com um exemplo e um contraexemplo, publicar e testar a restauração. Confirmar que BOs já decididos continuam vinculados à versão anterior.
4. **Homologação SISP.** Conferir as duas filas, a correspondência entre número e PDF e o retorno após salvar e marcar resolvido. Simular interrupção e concorrência antes de remeter um despacho deliberadamente autorizado pela unidade.

## Condições do piloto

O aplicativo e a extração rodam na estação. O texto entregue ao Codex é processado pelo serviço associado à autenticação do CLI. Validar na unidade a conta e o ambiente autorizados para dados reais. O piloto começa com casos fictícios. A implantação compartilhada exige definir quem pode publicar instruções e como identificar o responsável pelas alterações.

O modo não interativo recebe entrada padrão e aceita um esquema JSON para a resposta. [Documentação do Codex](https://developers.openai.com/codex/noninteractive)

## Situação em 08/12/2026

O piloto abre pelo arquivo `iniciar.bat`. As duas skills passaram pela validação estrutural. A sessão ChatGPT desta estação processou um BO fictício e devolveu JSON válido com as três modalidades de minuta.

Os sete testes de `test_piloto.py` passaram. Eles cobrem extração e gravação de um PDF fictício pelas duas filas, download imediato ou ambíguo, migração de um banco antigo fictício, preservação de revisão humana, aprovação no painel, reserva da remessa e publicação e restauração de instruções. As simulações de interface usam respostas controladas para permitir repetição.

Ficam para homologação o comportamento do portal SISP nas duas filas, os sinais de confirmação de gravação e resolução, e a adequação das notas e minutas aos critérios da unidade. O teste de integração com o Codex utilizou exclusivamente texto fictício.
