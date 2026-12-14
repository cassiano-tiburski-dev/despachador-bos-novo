# Triagem e notas

## Campos do BO

- Extraia unidade e município de registro do cabeçalho. Registre separadamente o município, endereço e data ou janela temporal do fato, preservando aproximações. Use os campos `local_bo` e `tipificacao_bo`, quando fornecidos, como transcrições do registro para comparação.
- Em `local_exato_fato`, indique somente a localização mais precisa sustentada pelo relato, incluindo a referência necessária para situá-la. Se o BO só trouxer o local genérico ou se a localização precisa estiver incerta, use string vazia. Em `capitulacao_juridica_inicial`, responda com o enquadramento em tese e o dispositivo, se pertinente. Encaminhe detalhes de fundamentação à síntese ou ao despacho.
- Mantenha os campos da ficha em frases breves, nomes ou termos específicos. Em cada campo, registre a informação que ele acrescenta. Concentre as circunstâncias narrativas na síntese. Para `descricao_sucinta_fatos`, use no máximo uma frase. Separe fonte de prova e objeto relacionado conforme seus papéis no relato.
- Em `registro_relacionado`, inclua somente números indicados como registros relacionados, excluindo o próprio BO. Em `procedimento_policial_relacionado`, inclua somente identificadores de IP, APF, AAI ou TC da PCSC efetivamente citados. Use ponto e vírgula entre identificadores e string vazia se ausentes. O raspador consulta os vínculos para verificar a fila.
- Organize envolvidos por papel descrito no BO. Registre nome completo, idade, apelido e vínculo quando documentados e pertinentes. Diferencie autoria indicada, suspeita genérica e autoria desconhecida.
- Indique testemunhas identificadas ou apenas mencionadas, a situação de imagens, laudos, documentos, mensagens, áudios e objetos quando mencionados, e a disponibilidade de cada fonte. Diferencie ausência de menção, negativa expressa, indício de existência e prova já disponível. Não sugira câmera sem referência no BO.
- Em campos textuais, use string vazia quando a informação estiver ausente ou incerta demais, salvo quando a própria instrução pedir indicação expressa da lacuna. Para violência doméstica, vulnerabilidade e requerimento de MPU, use Sim, Não ou Não informado. Reserve Não para negativa sustentada. Para cada campo de confiança, use Alta, Média, Baixa ou Não informado conforme a clareza do registro.
- Em `desejo_representar`, distinga representação, interesse na apuração, desinteresse, registro sem pedido de apuração, manifestação ambígua e ausência de informação. Inclua o que foi possível identificar também no resumo e nas minutas 2 e 3, mesmo quando a ação for incondicionada.
- Faça uma síntese técnica em texto simples, sem tabelas ou HTML, com uma informação por linha se usar tópicos. Evite repetir os campos estruturados. Se a narrativa só for parcialmente compreensível, indique até onde é possível reconstruí-la. Separe a capitulação registrada da hipótese jurídica que resultar dos fatos narrados.

## Seis notas de 0 a 1000

| Nota | Critérios e referências |
|---|---|
| Gravidade | Pena em abstrato, violência, resultado lesivo, emprego de arma e pluralidade de vítimas. Fatos claramente atípicos ou meramente civis aproximam-se de zero. Reserve valores próximos de 1000 a hipóteses extremas. O prompt usa 850 como teto indicativo para homicídio simples. |
| Viabilidade | Testemunhas identificadas, documentação, imagens, rastros digitais ou bancários e situação de flagrância documentada. Se uma condição de procedibilidade for efetivamente exigível e faltar de modo confirmado, use zero e fundamente. Se houver dúvida sobre exigibilidade ou manifestação, exponha a pendência. Em ação incondicionada, trate a colaboração somente como elemento prático. |
| Urgência | Risco atual, perecimento documentado de prova, necessidade de oitiva imediata, flagrante em curso, fuga ou destruição de elementos quando houver base para a avaliação. |
| Risco de reiteração | Histórico, sequência de episódios, vínculo com outros fatos e contexto que sustente a probabilidade de repetição. |
| Vulnerabilidade | Criança, adolescente, idoso, pessoa com deficiência, mulher em contexto de violência doméstica, vítima de racismo e outras condições concretas de proteção ou prioridade institucional. |
| Repercussão | Alcance social, institucional, local ou regional e impacto demonstrável na segurança. Atenção da imprensa ou clamor público exigem base no relato. |

Use faixas comparáveis para fatos semelhantes. Justifique as seis notas em `fundamentacao_triagem` com referências breves a trechos do BO e às lacunas pertinentes. A soma e a classe de prioridade são calculadas pelo app.
