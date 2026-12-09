# Vantagem — ofertas locais

Aplicação web com contas de usuário, banco SQLite, importador de encartes e painel administrativo. A verificação de ofertas está preparada para rodar de hora em hora no Linux com `systemd`.

## O que está incluído

- SQLite guarda ofertas, usuários, origem, período, estado da revisão e histórico dos preços observados. O histórico registra mudanças e uma amostra diária mesmo quando o preço fica igual.
- Importação do Iquegami para Viradouro e Bebedouro via Playwright.
- Catálogo semanal do [Savegnago Bebedouro](https://www.savegnago.com.br/bebedouro): preço atual e preço de tabela vêm de dados estruturados no HTML oficial. O coletor percorre páginas e atualiza o SQLite.
- PDF oficial do Savegnago como fonte complementar: com Gemini configurado, cada oferta identificada vai para revisão manual antes de entrar na página/comparação.
- Cadastro e login por e-mail e senha; cada conta escolhe cidade, recebe avisos ou altera a senha. As áreas administrativas são restritas à conta administrativa.
- Páginas privadas `/admin/revisar` e `/admin/comparar` para revisar o encarte e ver a análise de preços.
- Serviço Gunicorn e timer horário; mudanças de preço geram avisos, e a análise Gemini roda quando o conjunto de ofertas aprovadas muda.

## Instalação em Ubuntu/Debian

O passo a passo para publicar pelo GitHub e instalar em um servidor está em [`deploy/ubuntu-git/README.md`](deploy/ubuntu-git/README.md).

O instalador `instalar_servidor.sh` automatiza a preparação do ambiente, a migração do banco SQLite e a ativação dos serviços web e da coleta horária. Em uma instalação nova, clone o repositório para `/opt/vantagem` e rode `sudo bash instalar_servidor.sh`. Na primeira instalação, informe o e-mail e uma senha forte quando solicitado. Para domínio e HTTPS, siga também os passos de configuração do Nginx abaixo.

Use um domínio com HTTPS (por exemplo, Certbot/Let's Encrypt) antes de habilitar cookies seguros. Os caminhos de implantação abaixo usam `/opt/vantagem`.

1. Instale Git e clone o repositório publicado para `/opt/vantagem` (substitua `URL_DO_REPOSITORIO`):

   ```sh
   sudo apt update && sudo apt install -y git
   sudo git clone URL_DO_REPOSITORIO /opt/vantagem
   sudo useradd --system --home /opt/vantagem --shell /usr/sbin/nologin vantagem
   sudo mkdir -p /opt/vantagem/data /etc/vantagem
   sudo chown -R vantagem:vantagem /opt/vantagem
   ```

2. Instale Python, bibliotecas do Chromium e Nginx. Playwright pode precisar de bibliotecas adicionais no seu Ubuntu:

   ```sh
   sudo apt update
   sudo apt install -y python3 python3-venv python3-pip nginx
   cd /opt/vantagem
   sudo -u vantagem python3 -m venv .venv
   sudo -u vantagem .venv/bin/pip install -r requirements.txt
   sudo -u vantagem .venv/bin/playwright install --with-deps chromium
   ```

3. Gere o hash da senha e um segredo de sessão:

   ```sh
   cd /opt/vantagem
   .venv/bin/python -c 'from werkzeug.security import generate_password_hash; print(generate_password_hash(input("Senha: ")))' 
   openssl rand -hex 32
   ```

   Crie `/etc/vantagem/vantagem.env` com permissões restritas. Gemini e Web Push são opcionais até configurar as chaves:

   ```ini
   VANTAGEM_SECRET=COLOQUE_A_CHAVE_ALEATORIA
   VANTAGEM_USER=seu-email@example.com
   VANTAGEM_PASSWORD_HASH=COLOQUE_O_HASH_GERADO
   VANTAGEM_DB=/opt/vantagem/data/vantagem.sqlite3
   COOKIE_SECURE=1
   GEMINI_API_KEY=
   GEMINI_MODEL=gemini-3.1-flash-lite
   VAPID_PUBLIC_KEY=
   VAPID_PRIVATE_KEY=/etc/vantagem/vapid-private.pem
   VAPID_SUBJECT=mailto:seu-email@example.com
   ```

   ```sh
   sudo chown root:root /etc/vantagem/vantagem.env
   sudo chmod 600 /etc/vantagem/vantagem.env
   ```

   Para gerar chaves de notificação push, rode como root depois de instalar as dependências e copie `VAPID_PUBLIC_KEY` para o arquivo de ambiente:

   ```sh
   sudo /opt/vantagem/.venv/bin/python /opt/vantagem/gerar_vapid.py /etc/vantagem/vapid-private.pem
   sudo chown vantagem:vantagem /etc/vantagem/vapid-private.pem
   ```

   Para análise automática, gere uma chave no Google AI Studio e defina `GEMINI_API_KEY`. A extração visual do PDF e o resumo de comparação usam essa API; sem a chave, o PDF é salvo, mas nenhum preço dele é cadastrado. Confira a política de uso/cobrança do projeto Google escolhido.

4. Inicialize ou migre o banco SQLite existente. A migração cria a estrutura do histórico e semeia uma observação inicial a partir das ofertas já salvas:

   ```sh
   cd /opt/vantagem
   sudo -u vantagem .venv/bin/python database.py
   ```

5. Instale o serviço web e o timer:

   ```sh
   sudo cp deploy/vantagem.service deploy/atualizar-ofertas.service deploy/atualizar-ofertas.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now vantagem.service
   sudo systemctl enable --now atualizar-ofertas.timer
   sudo systemctl start atualizar-ofertas.service
   systemctl list-timers atualizar-ofertas.timer
   journalctl -u vantagem.service -n 50 --no-pager
   journalctl -u atualizar-ofertas.service -n 100 --no-pager
   ```

6. Troque `ofertas.seudominio.com` pelo seu domínio no arquivo Nginx, habilite o site e gere o certificado TLS:

   ```sh
   sudo cp deploy/nginx-vantagem.conf /etc/nginx/sites-available/vantagem
   sudo ln -s /etc/nginx/sites-available/vantagem /etc/nginx/sites-enabled/vantagem
   sudo apt install -y certbot python3-certbot-nginx
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot --nginx -d ofertas.seudominio.com
   ```

   O Nginx encaminha para Gunicorn em `127.0.0.1:8000`. Só exponha o site com HTTPS.

7. Acesse `https://seu-dominio/` e entre com as credenciais configuradas. A revisão de PDFs fica em `/admin/revisar`.

### Atualizações pelo Git

Depois de enviar uma versão para o repositório remoto, atualize o servidor com:

```sh
sudo bash /opt/vantagem/deploy/atualizar_servidor.sh
```

O script exige um checkout Git em `/opt/vantagem`, cria um backup SQLite em `data/backups/`, faz `git pull --ff-only`, instala dependências, aplica migrações e reinicia os serviços. `data/` está no `.gitignore` e não é incluída na cópia do instalador; o banco e a chave Gemini persistem entre deploys. Faça também backup externo periódico do SQLite.

## Execução manual

No Windows, prepare as dependências uma vez e instale o Chromium do Playwright:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

Depois abra o PowerShell na pasta do projeto e rode `powershell -ExecutionPolicy Bypass -File .\rodar_local.ps1`. O script prepara/migra o banco, inicia o site em `http://localhost:8001/login` e coleta ofertas agora e depois de hora em hora. Entre com `local@vantagem.test` / `Ofertas2026!`. Deixe a janela aberta; `Ctrl+C` encerra o servidor e o agendador local. As saídas das coletas ficam em `data\coleta-local.log`.

```sh
.venv/bin/python database.py
.venv/bin/python coletar_bancos.py
.venv/bin/gunicorn --workers 2 --bind 127.0.0.1:8000 server:app
```

`coletar_bancos.py` verifica o Iquegami nas duas cidades e o catálogo oficial do Savegnago Bebedouro a cada hora, guarda as ofertas no SQLite e tenta ler o PDF como complemento. PDF sem mudanças é ignorado. Se uma fonte falhar, o banco preserva as últimas ofertas válidas e o log registra o erro.

As coletas gravam o histórico por produto, mercado e cidade. Quando o preço muda, a rotina sinaliza aumento ou queda em relação à observação anterior e envia push aos usuários da cidade que ativaram avisos. A página `/historico` exibe as observações dos últimos 90 dias; a tela de ofertas informa a variação frente ao registro anterior. Os dados antigos existentes no SQLite viram o ponto de partida da linha do tempo.

As análises Gemini salvas podem ser consultadas em `/admin/analises`; cada registro mostra o resumo, o modelo, a data e os preços usados. A página está ligada ao menu da conta administrativa e à tela de comparações.

## Comparação, IA e notificações

A tela `/admin/comparar` compara nomes normalizados de ofertas já aprovadas. A igualdade é conservadora: só mostra nome igual e cidade igual; tamanhos e condições precisam ser conferidos. Gemini resume os números existentes, mas não escolhe preços, aprova candidatos nem altera o banco. A chave pode ser cadastrada na tela `/admin/configuracoes/gemini`; ela é guardada em arquivo separado dentro de `data/`, com permissão restrita, e lida pelo site e pelo coletor horário. O timer só chama o Gemini quando encontra mudanças nas ofertas aprovadas; com avisos ativados, envia a nova análise às contas inscritas que optaram por recebê-la. Para inscrever um celular, entre pelo navegador com HTTPS e toque em “Ativar avisos neste aparelho”. Configure também as chaves VAPID.

## Precisão do PDF

O importador guarda o PDF oficial com hash para evitar reprocessar cópias iguais. Com Gemini habilitado, envia o documento para leitura visual estruturada, mas coloca todos os candidatos em `/admin/revisar`; nenhum preço do Savegnago entra na página ou comparação até aprovação manual. Sem Gemini, arquiva o PDF e não inventa candidatos. Se a leitura não for confiável, confirme visualmente o bloco do produto e o preço no link original.

## Segurança e manutenção

- Mantenha segredos em `/etc/vantagem/vantagem.env`, nunca no repositório.
- Use HTTPS e troque o segredo de sessão se ele for exposto.
- Restrinja escrita ao usuário `vantagem` em `data/`; faça backup regular de `data/vantagem.sqlite3`.
- O SQLite atende a esta instalação pequena com várias contas. Para tráfego alto, planeje PostgreSQL.
- O cadastro é aberto e não exige confirmação por e-mail. Ainda não há recuperação de senha; usuários podem trocar a senha depois de entrar, e a senha administrativa continua gerenciada no servidor.
