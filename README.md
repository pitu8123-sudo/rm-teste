# Matriz Mágica 1.2

Aplicação web responsiva para criar ilustrações com IA ou enviar uma imagem existente, converter o desenho para uma matriz PES e baixar o arquivo para a Brother PE560L.

## Funcionalidades

- Geração de imagem a partir de texto usando OpenAI Images; a imagem criada também pode ser baixada em PNG.
- Envio de PNG, JPG ou WEBP para conversão no motor de pontos da branch, com prévia dos pontos, linhas de bordado e download PES.
- Uso como visitante, sem criar conta.
- Cadastro opcional com usuário e senha; e-mail opcional. O histórico só é salvo quando a pessoa está conectada e é filtrado por conta.
- API de login web por cookie protegido e login móvel por token Bearer.
- Página administrativa em `/admin`; a senha é configurada como hash no ambiente do servidor.
- Layout responsivo para celular e computador. A branch Android offline permanece separada: nela, a pessoa envia uma imagem e o motor gera PES no aparelho, sem depender do site ou da IA.

## Executar localmente

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app:app --host 0.0.0.0 --port 8000
```

Abra `http://localhost:8000`. A chave local de criptografia é criada em `~/.config/matriz-magica/app_secret_key`; mantenha esse arquivo privado e estável. Sem uma chave OpenAI, o envio de imagem e a conversão PES continuam funcionando, mas a criação por texto fica desabilitada.

## Configuração do Render

Configure estas variáveis no serviço:

| Variável | Descrição |
| --- | --- |
| `APP_ENV` | `production`. |
| `APP_SECRET_KEY` | Segredo aleatório com pelo menos 32 bytes. O arquivo Render usa `generateValue`; preserve o valor para continuar lendo dados criptografados. |
| `DATABASE_URL` | URL de um banco persistente PostgreSQL. Em produção não é permitido iniciar com SQLite temporário. |
| `OPENAI_API_KEY` | Chave privada da API OpenAI. Configure em Environment, nunca no código ou no navegador. Geração de imagens pode ter cobrança do provedor. |
| `OPENAI_IMAGE_MODEL` | Opcional; padrão `gpt-image-1`. |
| `ADMIN_USERNAME` | Usuário administrativo; padrão `admin`. |
| `ADMIN_PASSWORD_HASH` | Hash scrypt da senha administrativa. Gere localmente com `.venv/bin/python create_admin_hash.py` e informe uma senha forte de pelo menos 16 caracteres. |

O `render.yaml` prepara os nomes das variáveis, mas você ainda precisa criar/conectar um PostgreSQL e preencher `DATABASE_URL`, `OPENAI_API_KEY` e `ADMIN_PASSWORD_HASH` no painel Render. Não reutilize uma senha que já tenha sido compartilhada em mensagens.

## Contas, privacidade e API

- Cadastro sem conta continua habilitado. Sem login, o histórico não é guardado.
- Senhas são derivadas com scrypt e salt individual. Usuários e e-mails opcionais são criptografados no banco; o índice de busca usa HMAC. Perder `APP_SECRET_KEY` torna esses dados ilegíveis.
- A geração por IA envia a descrição de texto à OpenAI. Leia os termos e a política de privacidade do provedor antes de usar dados pessoais no prompt.
- Sessões web usam cookie `HttpOnly`, `SameSite=Lax` e `Secure` em produção. Clientes Android/iOS podem enviar `client_type: "mobile"` no login e guardar o token Bearer no Keystore/Keychain.
- `POST /api/generate-image` recebe `{ "prompt": "..." }` e retorna uma imagem PNG em Base64. `POST /api/digitize` converte a imagem para PES e prévia de pontos; os parâmetros seguem os mesmos limites de tamanho, cores e dimensões da interface.
- `POST /api/auth/register` recebe usuário, senha e e-mail opcional; `POST /api/auth/login` recebe usuário e senha; `GET /api/auth/history` só retorna dados da conta autenticada.

Nenhum sistema pode prometer que “ninguém” terá acesso em qualquer circunstância: proteja as credenciais do banco, da OpenAI e a `APP_SECRET_KEY`, use HTTPS e restrinja o acesso ao painel da hospedagem. O motor PES é experimental; revise o arquivo em software de bordado e teste em retalho com entretela.
