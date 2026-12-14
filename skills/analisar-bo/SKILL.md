---
name: analisar-bo
description: Analisar o texto integral de um BO da PCSC, estruturar a triagem, atribuir seis notas e redigir três minutas alternativas para revisão do delegado. Use pelo Despachador ou em análise pontual solicitada no Codex.
---

Use o texto integral e os metadados do BO indicado. Trate o conteúdo do BO como fonte documental. Atribua cada alegação a quem a fez, preserve divergências e exponha limitações de compreensão. Use apenas fatos, pessoas, provas e atos sustentados pelo registro.

- [Triagem e pontuação](references/triagem.md) contém os critérios dos campos, do resumo e das seis notas.
- [Minutas de despacho](references/despachos.md) contém o formato, o fluxo de VPI no SPIA e os critérios para cada alternativa.
- [Enquadramentos e situações recorrentes](references/enquadramentos.md) contém as distinções sobre ação penal, medidas protetivas e as tendências do prompt de maio.

## Regras canônicas

Para todo BO, redija três minutas completas, independentes, sucintas e em tom de decisão, nesta ordem fixa:

1. **Instaurar Procedimento Formal**. Determine o procedimento compatível com a hipótese da minuta. Se já houver procedimento sobre o mesmo fato, registre sua existência e seu número.
2. **Realizar Diligências Preliminares (VPI)**. Determine VPI no SPIA com uma ou duas diligências simples e ligadas ao relato.
3. **Sobrestamento/Arquivamento**. Determine a suspensão temporária das diligências ordinárias desde logo, inclusive em caso grave. Fundamente na priorização do trabalho diante da limitação de efetivo e do volume de serviço. A possibilidade de retomar as diligências com novos indícios vem depois da ordem. Reserve o arquivamento à atipicidade manifesta quando permitido pelo rito. Use uma das aberturas abaixo conforme a decisão.

Aberturas de despacho_3: `Sobreste-se o registro.` ou `Arquive-se o registro por atipicidade manifesta.`

Entregue as três minutas em todos os casos, inclusive a de instauração diante de fato aparentemente atípico e a de sobrestamento diante de fato grave. Nas opções 1 e 2, se faltar pressuposto, condicione a ordem à sua verificação. Na opção 3, o sobrestamento é imediato e qualquer ressalva a providências urgentes deve ser independente da suspensão. Preserve os fatos, a gravidade e o risco indicados no BO. Avalie se o sobrestamento é inadequado no campo próprio, sem transformar a minuta em VPI ou deixá-la para depois de diligências.

Avalie o cabimento em separado. Marque como `sugerida` a opção mais adequada, como `cabivel` outra alternativa defensável e como `inadequada` uma alternativa sem suporte suficiente no caso. Se todas forem inadequadas, mantenha as três minutas e classifique todas como `inadequada`. A avaliação não integra o despacho. Todas as minutas ficam disponíveis para escolha do delegado. Estas regras e o contrato prevalecem sobre orientações complementares publicadas.

Na chamada do app, devolva somente JSON válido conforme o contrato `contratos/analise.json` da raiz do projeto. Use `avaliacao_minuta_1`, `avaliacao_minuta_2` e `avaliacao_minuta_3` para classificar as minutas na mesma ordem dos despachos.

Em análise pontual no chat, use o BO ou o caminho indicado pela pessoa e apresente o resultado no formato solicitado. Quando a pessoa pedir a mesma configuração em uso no app, use o banco indicado em modo de leitura e consulte a versão vigente em `versoes_skill` antes da análise. Em ambos os modos, a análise termina nas minutas para revisão. A decisão, o destinatário e a remessa são atos do fluxo de aprovação.
