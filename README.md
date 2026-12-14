# Despachador de BOs

Piloto local para obter boletins, preparar minutas com Codex, revisar e remeter despachos. O [planejamento](PLANEJAMENTO.md) registra a origem dos componentes e os critérios de homologação.

## Abrir na estação

Execute `iniciar.bat`. No Windows, ele dá preferência ao ambiente Python em `%USERPROFILE%\.despachador-bos\venv`, fora da pasta do projeto compartilhada pelo Google Drive. Para instalar esse ambiente em outra estação, execute na pasta do projeto:

```powershell
$ambiente = Join-Path $env:USERPROFILE '.despachador-bos\venv'
python -m venv $ambiente
& (Join-Path $ambiente 'Scripts\python.exe') -m pip install -r requirements.txt
.\iniciar.bat
```

O app procura o executável na pasta da instalação oficial do Windows e no PATH. Depois de instalar, confira `codex --version` e `codex login status` em um novo PowerShell. Se precisar entrar, execute `codex login`. Feche o terminal do Despachador e abra novamente pelo `iniciar.bat`. [Instalação do Codex CLI](https://learn.chatgpt.com/docs/cli#install-codex)

O app envia o texto integral de um BO por chamada ao serviço da conta ChatGPT. A conexão com o SISP continua nos scripts Selenium. O cadastro de destinatários utiliza o nome exibido pelo SISP.

## Login assistido no SISP

1. Para preencher o CPF automaticamente, informe-o em **Login em duas etapas facilitado → Outlook** e clique em **Salvar configuração**. O app guarda o CPF e o ID do aplicativo em `config_login.local.json`, na pasta do Despachador. Na ausência de configuração local, usa `SISP_USUARIO` e `OUTLOOK_CLIENT_ID` do ambiente ou do `.env`.
2. Ao acionar uma das coletas ou a remessa, o Despachador abre o SISP no Chrome e clica em **Entrar no SISP**. Ao escolher **Entrar com gov.br**, o CPF é preenchido na tela oficial de identificação. Clique em **Continuar** e siga no navegador. O CPF também pode ser preenchido no formulário inicial do CIASC, se você optar pelo acesso com código por e-mail.
3. Escolha **Unidade do SISP** antes de iniciar uma das coletas. Para incluir outra opção, use **Configurações → Unidades policiais**. Após o login, o app abre **BO Integrados → Adm. Despachos** e segue para **Registros desta Unidade** ou **Encaminhamentos → Recebidos de outra unidade**, conforme o botão acionado.
4. As duas coletas leem a seção **Pendentes** da fila selecionada e consultam o banco da unidade escolhida. Um BO com texto integral salvo é pulado. Um PDF local já vinculado pode ser reaproveitado para extrair o texto. O Despachador executa uma coleta por vez por banco.
5. Na remessa, o Despachador faz o percurso até a fila escolhida e começa quando a seção **Pendentes** e a pesquisa estão visíveis. Se for preciso navegar manualmente, abra a aba indicada durante a espera. **Ctrl+C** cancela a rodada no terminal.

As variáveis de senha e segredo do autenticador antigo deixaram de ser necessárias.

### Permissão de rede local no Chrome

As coletas e a remessa usam o mesmo perfil dedicado, em `.chrome-sisp/`. O Chrome pode guardar nesse perfil a permissão que você conceder ao SISP. Se a primeira autenticação ficar em **Aguarde…**, abra **F12 → Application → Service Workers**, marque **Bypass for network** e aceite o aviso de rede local do SISP. Na próxima rodada, teste com o Service Worker ativo. [Permissão de rede local do Chrome](https://developer.chrome.com/blog/local-network-access)

Depois da remessa, o Chrome fica aberto para conferência. Feche a janela do SISP quando terminar para liberar o perfil para a próxima rodada. O perfil dedicado fica separado do seu perfil pessoal do Chrome.

## Configurações

- **Unidades policiais** permite cadastrar e remover unidades da lista de coleta. Use o nome exibido no seletor do SISP. O Despachador salva a lista no banco local.
- **Policiais destinatários** reúne o cadastro e a consulta de nome no SISP, cargo e CPF. Apenas o nome é obrigatório. Os destinatários cadastrados aparecem em **Minutas e decisão** e também podem ser incluídos pelo botão **Adicionar** na ficha do BO.
- **BOs anteriores** permite copiar BOs do banco antigo para a unidade escolhida. Confira a unidade de trabalho de cada BO antes de atribuir. O campo registrado no próprio BO pode indicar a origem. A cópia preserva os dados e vínculos aos PDFs, e a base anterior conserva os originais.

## Testar a conexão com o Hotmail pelo app

1. No [Microsoft Entra](https://entra.microsoft.com/), crie um registro para o Despachador em **Registros de aplicativos → Novo registro**. Selecione **Somente contas pessoais da Microsoft** e copie a **ID do aplicativo (cliente)** na visão geral.
2. Em **Autenticação → Adicionar uma plataforma**, selecione **Aplicativos móveis e da área de trabalho** e cadastre `http://localhost` como URI de redirecionamento. Em **Permissões de API**, adicione as permissões delegadas **Microsoft Graph → Mail.ReadBasic** (usada no teste da aba Outlook) e **Microsoft Graph → Mail.Read** (necessária para ler o código de uso único enviado pelo CIASC no corpo do e-mail). O Despachador solicita o consentimento ao conectar. [Autenticação interativa da Microsoft](https://learn.microsoft.com/en-us/entra/msal/python/getting-started/acquiring-tokens#acquire-token-interactive) · [Referência das permissões](https://learn.microsoft.com/en-us/graph/permissions-reference#mail-permissions)
3. No Despachador, abra **Login em duas etapas facilitado → Outlook**, cole a ID e clique em **Salvar configuração**. Use **Testar conexão com Outlook** para conferir o acesso e autorize com sua conta Hotmail na página da Microsoft.
4. Se a mensagem `Teste Graph 8421` ainda estiver nessa conta, o app exibe o assunto e a data em UTC. Se precisar, envie um e-mail comum para você mesmo com esse assunto e repita o teste.
5. Com o CPF e a ID do aplicativo configurados e a opção **Usar Outlook para preencher o código de uso único do SISP** marcada na mesma aba, ao iniciar uma coleta ou remessa o Despachador solicita autorização à Microsoft em memória, envia o CPF, aguarda o e-mail de `nao-responda@ciasc.sc.gov.br` recebido após a solicitação, preenche o código no formulário do SISP e clica em **Ok**. Caso algo falhe ou você prefira entrar via gov.br, basta concluir manualmente no Chrome.

O registro exige acesso a um diretório Microsoft Entra com permissão para registrar aplicativos. O Hotmail pessoal é a conta que autoriza a consulta à caixa. O consentimento do Graph Explorer vale somente para o Graph Explorer. [Pré-requisitos de registro](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app)

O acesso ao Outlook é delegado sob demanda e o token permanece somente em memória durante a tentativa, sem `offline_access` nem gravação em disco.

## Configurar conta Google (Gmail) para o login facilitado

1. Acesse o [Google Cloud Console](https://console.cloud.google.com/) e crie um projeto pessoal (ex.: `Despachador BOs`).
2. Em **APIs e serviços → Biblioteca**, procure **Gmail API** e clique em **Ativar**.
3. Em **Google Auth Platform → Público-alvo** (ou *Tela de permissão OAuth*), configure como **Externo**, mantenha em modo **Teste** e adicione o seu e-mail Gmail em **Usuários de teste**.
4. Em **Acesso a dados** (escopos), adicione o escopo somente leitura `https://www.googleapis.com/auth/gmail.readonly`.
5. Em **Clientes** (ou *Credenciais → Criar credenciais → ID do cliente OAuth*), selecione **App para computador** (*Desktop app*) e copie o **ID do cliente (Client ID)** e a **Chave secreta do cliente (Client Secret)**.
6. No Despachador, abra **Login em duas etapas facilitado → Google**, informe CPF, Client ID e Client Secret, clique em **Salvar configuração do Google** e depois em **Testar conexão com Google** (ou marque **Usar Google (Gmail) para preencher o código de uso único do SISP**).
7. Na tela do Google, autorize o acesso somente leitura. Como o projeto fica em modo **Teste** apenas para o seu e-mail, clique em **Avançado → Acessar (não seguro)** se o aviso de app não verificado aparecer.

O fluxo usa OAuth 2.0 com PKCE em retorno local (`127.0.0.1`) e `access_type=online`: o token fica apenas em memória durante a tentativa, sem gravação em disco.

## Processar BOs pelo app

1. Abra `iniciar.bat` e acesse o endereço local mostrado no terminal. Se necessário, confira a sessão com `codex login status` e autentique com `codex login`.
2. Na aba **BOs e despachos**, escolha **Unidade do SISP**. A lista, a análise e a remessa usam o `bos.db` próprio dessa unidade, dentro de `bos_unidades/` por padrão. Novos PDFs ficam em subpastas de `pdf_bos/` por unidade. Se precisar indicar outra base de configurações ou importar BOs anteriores, aponte `BOS_DB_PATH` para uma cópia consistente do SQLite e use **Configurações → BOs anteriores** para fazer a atribuição.
3. Defina **BOs por rodada** e clique em **Processar pendentes com Codex**. O app chama o Codex CLI e envia o texto de um BO por solicitação. O processamento acontece em uma sessão própria do CLI. O app seleciona BOs com texto integral que ainda aguardam análise e grava somente as respostas que passam na validação.
4. Clique em uma linha da tabela à esquerda e use **↑** ou **↓** para percorrer os BOs por prioridade. A ficha à direita abre **Dados do registro e análise**. Use **Síntese** ou **Texto integral extraído** para consultar as narrativas.
5. Em **Minutas e decisão**, marque **Escolher** ao lado do tipo da minuta desejada. Indique o destinatário se couber. Use **+** para cadastrar alguém sem sair da ficha. O botão **Aprovar e colocar na fila de remessa** registra o tipo escolhido como decisão. Com BOs aprovados, o painel libera **Enviar registros desta unidade** e **Enviar recebidos de outra unidade**. O app aguarda a fila aparecer, pesquisa pelo número completo em **Pendentes** e remete os BOs encontrados. BOs ausentes ficam aprovados para outra rodada. Em `EM_ENVIO` ou `CONFERIR_SISP`, consulte o BO no portal antes de liberar outra tentativa.
6. Se precisar ajustar notas, use as réguas de **Critérios de prioridade · Revisar pontuação**, na última seção da tela. **Salvar pontuação** atualiza a ordem da lista. A seção também reúne a fundamentação original da triagem e a confiança por critério.

Cada análise entrega três minutas na ordem fixa de instauração, VPI e sobrestamento ou arquivamento. O destaque azul identifica a **Opção sugerida pela IA**. As opções consideradas inadequadas aparecem em vermelho. Se todas forem inadequadas, as três continuam disponíveis, sem indicação em azul. O delegado pode escolher e editar qualquer minuta. Os BOs analisados antes da atualização mantêm as minutas gravadas e aparecem sem classificação de adequação.

## Pedir uma melhoria pelo app

1. Abra **Aprimoramento das instruções**, preencha o nome e digite o pedido em **Sugerir melhoria**.
2. Clique em **Registrar pedido**, selecione-o e clique em **Preparar proposta com Codex**. O Codex apresenta apenas os trechos vigentes e propostos, com uma justificativa breve. O pedido pode revisar regras da skill, inclusive as canônicas, e as orientações complementares.
3. Use **Ajustar proposta** para editar as redações antes de publicar. Clique em **Publicar proposta revisada** quando estiver de acordo. A análise passa a seguir a nova versão publicada. **Histórico e restauração** permite recuperar o texto completo de uma versão anterior. A ficha registra a versão usada. O piloto usa identificação declarada e roda em estação local.

## Acionar o Codex aqui no chat

Abra este projeto no Codex e indique o pedido e a skill pelo caminho. Exemplos que podem ser copiados:

> Use `skills/analisar-bo/SKILL.md` e suas referências para analisar este BO fictício. Entregue a síntese, as notas e as três minutas no chat.

> Use `skills/analisar-bo/SKILL.md` para analisar apenas o BO [número] no banco local [caminho]. Consulte as instruções vigentes em `versoes_skill`, leia o banco em modo somente leitura e entregue o resultado no chat.

> Use `skills/revisar-instrucoes-bo/SKILL.md` para propor uma regra sobre [situação]. Mostre os trechos atuais e os propostos, com uma justificativa breve.

O chat serve para análise pontual, comparação de minutas e manutenção das skills. Para processar a fila e gravar as análises no painel, use o botão do app. Para publicar uma orientação complementar e registrá-la no histórico, use **Aprimoramento das instruções**.

## Origem e atualização das instruções

A skill [analisar-bo](skills/analisar-bo/SKILL.md) incorpora o arquivo `PROMPTS AJUSTADOS PARA ADM DESPACHOS V2 28 05 2026.txt` do raspador de referência. Seus critérios de triagem, minutas e enquadramento estão nas referências da própria skill. A skill [revisar-instrucoes-bo](skills/revisar-instrucoes-bo/SKILL.md) prepara as propostas dos delegados. O app registra atualizações da base do projeto ao abrir enquanto a base vigente for a do projeto. Depois de publicar ajustes na própria base, o app mantém a versão aprovada. Os BOs já analisados continuam associados à versão usada.
