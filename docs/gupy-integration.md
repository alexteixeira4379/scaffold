# Integração individual com a Gupy

O candidato autoriza a integração no painel em **Configurações → Informações**. A API de candidatos recebe a autorização e os dados específicos da Gupy em `GET/PUT /candidates/{candidate_id}/integrations/gupy`, autenticada com o JWT do próprio candidato. O CPF e a autodeclaração usam os dados já existentes em Respostas. O telefone vem da conta e o currículo vem do perfil canônico. Compartilhar a autodeclaração exige consentimento próprio, que começa desmarcado.

## Elegibilidade e atualização

A integração aguarda nome, CPF válido, telefone, nascimento, país de origem, CEP, endereço, cidade, UF e currículo concluído. Número e complemento são opcionais. O fluxo inicial atende a candidatos que usam CPF e selecionam Brasil como país de origem. O currículo pode vir de conclusão no cadastro, de sessão concluída do construtor/importador ou da edição direta com título, resumo e as seções de experiências, formação e idiomas preenchidas ou revisadas.

Alterações de conta, telefone verificado, respostas para candidaturas, edição de currículo, importação confirmada e conclusão do construtor reavaliam a integração. Se o perfil mudou, a integração aguarda a nova revisão até que o Login Bridge conclua a sincronização. Se o CPF ou país de origem diverge do vínculo já registrado, o caso exige revisão da identidade. A revogação bloqueia novas operações, invalida a geração local e remove as credenciais salvas. Um vínculo externo existente continua registrado para evitar a criação de conta duplicada e exige revisão se o candidato autorizar novamente.

## Dados e mensagens

A migração de core `0065` cria as tabelas de conexão, dados de cadastro e credenciais. A chave é o par candidato e ambiente. A conexão vincula uma única caixa de e-mail ativa do candidato e um perfil de navegador próprio. A senha protegida e a identificação de login são mantidas pelo Login Bridge no registro de credenciais, separado do estado público. A disponibilidade para candidaturas exige autorização, conta e caixa verificadas, sessão autenticada e revisão aplicada igual à revisão desejada.

Os eventos usam a outbox do serviço que atualizou o estado. Além do envelope padrão com o candidato, carregam apenas `environment`, `generation` e `revision`.

| Evento | Destino | Condição |
| --- | --- | --- |
| `gupy.account.requested` | `login-bridge.gupy.account` | Primeira conta elegível ou sessão que precisa de novo login |
| `gupy.profile.sync.requested` | `login-bridge.gupy.profile` | Conta disponível e revisão de perfil pendente |
| `gupy.integration.ready` | `matching.lifecycle` e `ats-application.lifecycle` | Conta e sessão disponíveis, última revisão aplicada |

`GUPY_INTEGRATION_ENABLED` controla o início do cadastro e da sincronização a partir das APIs. Começa desativada. Use o mesmo `EMAIL_ENVIRONMENT` do Email API nos serviços da integração para localizar as caixas existentes. Na ausência dessa variável, o identificador de caixa continua sendo `test`, conforme o padrão do Email API.
