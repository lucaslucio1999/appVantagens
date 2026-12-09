# Publicar o Vantagem no Git e instalar no Ubuntu

Este guia publica o código-fonte no GitHub e instala a aplicação em um servidor Ubuntu. O banco SQLite, os encartes e as chaves ficam fora do Git, em `data/` e `/etc/vantagem/`.

## 1. Criar um repositório no GitHub

Crie um repositório vazio no GitHub, por exemplo `vantagem-ofertas`. Não marque as opções para adicionar README, licença ou `.gitignore`; o projeto já tem esses arquivos. Copie a URL HTTPS do repositório, no formato `https://github.com/USUARIO/vantagem-ofertas.git`.

## 2. Instalar Git no computador e publicar a aplicação

No PowerShell do Windows, instale Git for Windows se ainda não estiver instalado:

```powershell
winget install --id Git.Git -e --source winget
```

Feche e reabra o PowerShell. Entre na pasta do projeto e confira se Git está disponível:

```powershell
git --version
cd "CAMINHO-DA-PASTA-DO-PROJETO"
```

Configure seu nome e e-mail para os commits, e publique o projeto:

```powershell
git config --global user.name "Seu nome"
git config --global user.email "seu-email@example.com"
git init
git branch -M main
git add .
git status --short
git commit -m "Publica aplicação Vantagem"
git remote add origin https://github.com/USUARIO/vantagem-ofertas.git
git push -u origin main
```

No primeiro `git push`, o Git Credential Manager abre a autenticação do GitHub no navegador. Complete o login para autorizar o envio.

Antes do commit, confira a lista de `git status`: não devem aparecer `data/`, `.env`, `.venv/`, `python_packages/` nem `sources/`. Esses caminhos estão ignorados pelo `.gitignore`. Se um banco ou uma chave já tiver sido adicionada ao histórico Git, removê-la do diretório atual não apaga as cópias antigas do histórico; nesse caso, remova o segredo do histórico e gere uma chave Gemini nova.

## 3. Instalar Git e preparar o diretório no Ubuntu

Conecte-se ao servidor por SSH. Instale Git e crie a conta de serviço e o diretório da aplicação:

```sh
sudo apt update
sudo apt install -y git openssh-client
git --version
sudo useradd --system --home /opt/vantagem --shell /usr/sbin/nologin vantagem
sudo install -d -o vantagem -g vantagem /opt/vantagem
```

### Se o repositório for público

Clone-o como o usuário de serviço para que as próximas atualizações Git tenham as permissões corretas:

```sh
sudo -u vantagem git clone https://github.com/USUARIO/vantagem-ofertas.git /opt/vantagem
```

### Se o repositório for privado

Crie uma chave SSH de leitura para o usuário de serviço e cadastre a chave pública nas Deploy keys do repositório GitHub. Deixe a opção de escrita desativada:

```sh
sudo install -d -o vantagem -g vantagem -m 700 /etc/vantagem/git-deploy
sudo -u vantagem ssh-keygen -t ed25519 -N "" -C "vantagem-servidor" -f /etc/vantagem/git-deploy/id_ed25519
sudo cat /etc/vantagem/git-deploy/id_ed25519.pub
```

No GitHub, abra o repositório em **Settings → Deploy keys → Add deploy key** e cole a chave pública. Não habilite acesso de escrita. Confirme a identidade do servidor na primeira conexão e clone usando a chave. O comando seguinte também grava a configuração SSH privada no `.git/config`, para o atualizador continuar autenticando:

```sh
sudo -u vantagem ssh -i /etc/vantagem/git-deploy/id_ed25519 -o IdentitiesOnly=yes -o UserKnownHostsFile=/etc/vantagem/git-deploy/known_hosts -T git@github.com
sudo -u vantagem env GIT_SSH_COMMAND='ssh -i /etc/vantagem/git-deploy/id_ed25519 -o IdentitiesOnly=yes -o UserKnownHostsFile=/etc/vantagem/git-deploy/known_hosts -o StrictHostKeyChecking=yes' git clone git@github.com:USUARIO/vantagem-ofertas.git /opt/vantagem
sudo -u vantagem git -C /opt/vantagem config core.sshCommand 'ssh -i /etc/vantagem/git-deploy/id_ed25519 -o IdentitiesOnly=yes -o UserKnownHostsFile=/etc/vantagem/git-deploy/known_hosts -o StrictHostKeyChecking=yes'
```

Na primeira conexão, confira que o servidor exibido é `github.com` antes de aceitar a chave do host. A chave privada fica fora do checkout em `/etc/vantagem/git-deploy/` e nunca deve ser enviada ao GitHub. O comando `ssh -T` pode terminar com código 1 mesmo quando autentica corretamente; confira a mensagem de autenticação do GitHub.

## 4. Instalar a aplicação

Rode o instalador. Ele instala Python, Nginx e dependências, prepara o SQLite, pergunta o e-mail administrativo e a senha, e ativa o serviço web e a coleta horária:

```sh
sudo bash /opt/vantagem/instalar_servidor.sh
```

Confira se o site e o agendador iniciaram:

```sh
sudo systemctl status vantagem.service atualizar-ofertas.timer
sudo systemctl list-timers atualizar-ofertas.timer
sudo journalctl -u vantagem.service -n 50 --no-pager
sudo journalctl -u atualizar-ofertas.service -n 100 --no-pager
```

O serviço web escuta em `127.0.0.1:8000`. Não exponha essa porta diretamente à internet.

## 5. Configurar domínio e HTTPS

Crie um registro DNS `A` apontando seu domínio para o IP do servidor e libere as portas 80 e 443 no firewall. Instale uma configuração Nginx HTTP inicial:

```sh
sudo tee /etc/nginx/sites-available/vantagem >/dev/null <<'NGINX'
server {
    listen 80;
    server_name ofertas.seudominio.com;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }
}
NGINX
sudo ln -s /etc/nginx/sites-available/vantagem /etc/nginx/sites-enabled/vantagem
sudo apt install -y certbot python3-certbot-nginx
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d ofertas.seudominio.com
```

Substitua `ofertas.seudominio.com` pelo domínio real. O Certbot obtém o certificado e configura HTTPS no Nginx. Depois acesse `https://ofertas.seudominio.com/`.

## 6. Configurar Gemini e avisos no celular

Entre como administrador. Configure a chave Gemini em `/admin/configuracoes/gemini`. Para push no celular, gere as chaves VAPID no servidor e inclua a chave pública e o caminho da chave privada em `/etc/vantagem/vantagem.env`:

```sh
sudo /opt/vantagem/.venv/bin/python /opt/vantagem/gerar_vapid.py /etc/vantagem/vapid-private.pem
```

Defina `VAPID_PUBLIC_KEY` com o valor impresso, e confirme que `VAPID_PRIVATE_KEY=/etc/vantagem/vapid-private.pem` e `VAPID_SUBJECT` estão corretos. Proteja o arquivo e reinicie o serviço:

```sh
sudo chmod 600 /etc/vantagem/vantagem.env /etc/vantagem/vapid-private.pem
sudo chown root:root /etc/vantagem/vantagem.env
sudo chown vantagem:vantagem /etc/vantagem/vapid-private.pem
sudo systemctl restart vantagem.service
```

Cada pessoa precisa entrar pelo navegador no celular e ativar as notificações. A coleta ocorre a cada hora; avisos de preço são gerados quando uma variação é detectada.

## 7. Publicar atualizações

No computador, depois de editar o código:

```powershell
git add .
git status --short
git commit -m "Descreve a alteração"
git push
```

No servidor, atualize a aplicação:

```sh
sudo bash /opt/vantagem/deploy/atualizar_servidor.sh
```

O atualizador salva um backup do SQLite em `data/backups/`, baixa a versão nova, aplica migrações, reinicia os serviços e inicia uma coleta. O diretório `data/` não é substituído pelo Git.
