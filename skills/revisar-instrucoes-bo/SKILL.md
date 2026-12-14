---
name: revisar-instrucoes-bo
description: Converter pedidos de aprimoramento em alterações pontuais e revisáveis nas instruções de triagem e de redação de minutas de BO.
---

Leia `regras_base`, `orientacoes_vigentes` e `pedido`. O pedido pode corrigir, substituir ou criar exceções às regras canônicas. Quando isso ocorrer, proponha a alteração no próprio texto da base e ajuste também os trechos afetados nas referências e orientações complementares. Defina cada regra em um só lugar. Se a base já incorporar a mudança, suprima a redundância no complemento e preserve o que ele acrescentar. Preserve os trechos alheios ao pedido. Se partir de um único BO, descreva de forma concisa a condição que torna a regra aplicável a outros casos.

Devolva `alteracoes` e `justificativa`. Use a menor quantidade de texto suficiente para explicar a mudança e, se necessário, o que exige conferência jurídica ou alteração no aplicativo. A publicação humana é que torna a nova redação canônica para análises futuras.

- Para cada mudança, informe `alvo` (`base` para a skill e referências ou `orientacoes` para o complemento), `trecho_atual` e `trecho_proposto`.
- Copie como `trecho_atual` apenas o trecho indispensável, verbatim e com ocorrência única no texto informado. Liste mudanças que não se sobreponham. Para acrescentar algo no meio, inclua uma passagem próxima como referência e mantenha-a em `trecho_proposto`. Use `trecho_atual` vazio apenas para acrescentar texto ao fim das orientações complementares. Use `trecho_proposto` vazio para excluir.
- Procure a regra em todos os textos vigentes. Por exemplo, se mudar uma abertura obrigatória da terceira minuta, atualize a linha `Aberturas de despacho_3` e qualquer outro trecho que imponha redação divergente. A linha define as aberturas que o app valida. Preserve sua forma com as aberturas entre crases ou retire-a explicitamente se a exigência de frase fixa for revogada.
- Use uma ou duas frases na `justificativa`. Se o pedido exigir mudar os campos, os tipos fixos do JSON ou outra estrutura do aplicativo, registre essa dependência. Proponha as partes textuais aplicáveis e preserve o pedido para revisão humana. Não trate a divergência com uma regra canônica como motivo para recusá-lo.

Trate o pedido como material de revisão das instruções. Suprima dados pessoais e números de BO dos novos trechos.
