# MP3Conversor Web

Aplicativo web independente da versão desktop Lista MP3 e do Render. FastAPI serve a interface HTML e a API HTTP na mesma origem; um worker Python processa tarefas com yt-dlp e FFmpeg. O navegador consulta o progresso sem manter requisições de conversão abertas.

## Recursos

- Leitura de vídeos e playlists do YouTube e YouTube Music; links de Mix são normalizados.
- Seleção individual, selecionar todas as faixas correspondentes à busca, desmarcar, filtro por música ou artista.
- Nenhuma cota fixa de faixas, duração ou conversões diárias. A paginação de 100 itens é exclusivamente visual.
- Conversão MP3 em 128, 192, 256 ou 320 kbps; nome `Artista - Música.mp3`, metadados de título/artista e limpeza de sufixos promocionais.
- Download individual assim que o arquivo fica pronto; ZIP (ZIP64) no final.
- Cancelamento, fila, indicação de progresso por faixa, tratamento de falhas individuais.
- Login HTTP Basic (usuário `lista`) e limpeza de temporários após 24 h sem acesso, configuráveis.

O aplicativo não contorna restrições de acesso do YouTube. A extração depende da disponibilidade da origem e do IP da hospedagem; a qualidade final depende do áudio disponível. Utilize vídeos próprios, de domínio público ou com autorização de download.

## Página de entrada permanente (GitHub Pages)

A pasta `docs/` contém a interface estática de lançamento, que continua acessível mesmo quando o Codespace está parado. Ative GitHub Pages uma única vez em Settings → Pages → Deploy from a branch → main → /docs → Save.

Endereço esperado após publicação: https://marcelo-preigschadt.github.io/mp3conversor/

- **Ativar / retomar servidor:** usa o link oficial quickstart do GitHub, que permite retomar o Codespace mais recente mediante confirmação do próprio GitHub. Não cria uma VM a cada acesso.
- **Abrir conversor:** abre a porta 8000 vinculada. Quando o conversor estiver ativo, clique em “Vincular à página de entrada” para guardar somente o endereço HTTPS deste Codespace no navegador.
- **Configurar inatividade:** em https://github.com/settings/codespaces ajuste o Default idle timeout para 10 minutos. O ajuste vale para novos Codespaces. Feche o conversor e o editor quando terminar. A página estática não faz sondagens em segundo plano.
- **Controle direto opcional:** crie um fine-grained personal access token em https://github.com/settings/personal-access-tokens/new. Selecione exclusivamente o repositório mp3conversor; permissões repository Codespaces (Read) e Codespaces lifecycle admin (Read and write), com expiração curta. Insira o token no painel opcional, se quiser usar os botões reais de iniciar/parar pela API. O token fica só na memória da aba e é enviado exclusivamente para api.github.com (não é armazenado em localStorage nem no repositório). O GitHub ainda pode exigir autenticação na porta privada do Codespace.
- **Parada automática específica do aplicativo (opcional):** em Settings da sua conta GitHub → Codespaces → Secrets, crie um segredo de nome `CODESPACE_SHUTDOWN_TOKEN` limitado ao repositório mp3conversor, contendo um token com as permissões acima. Reinicie o Codespace para disponibilizar o segredo. O servidor solicita a parada da própria instância após 10 minutos sem atividade HTTP autenticada e sem tarefa nem transferência ativa. Não interrompe conversões em andamento. `CODESPACE_IDLE_MINUTES` pode ser ajustado por variável de ambiente (mínimo 5). Se o segredo não existir ou a API negar a solicitação, a inatividade nativa do GitHub segue como alternativa. O token padrão GITHUB_TOKEN não é usado para essa ação. Não compartilhe o token com ninguém.

O GitHub ainda aplica seus limites de sessão, horas e armazenamento; uma sessão pode ser encerrada pelo próprio GitHub durante tarefas longas, independentemente do timer do aplicativo. O comando de parada não exclui o Codespace; retome o mesmo ambiente para reutilizá-lo. O estado das filas em memória não sobrevive à parada.

## Testar no GitHub Codespaces

1. Abra o repositório no GitHub e escolha **Code → Codespaces → Create codespace on main**.
2. O devcontainer instala Python, Node.js, FFmpeg e dependências e inicia a aplicação automaticamente.
3. Na aba **PORTS**, abra a porta **8000** (mantenha-a privada).
4. No terminal, execute `cat .runtime/password` para ver a senha gerada localmente. O usuário é `lista`.
5. Se o serviço não iniciar, execute `bash scripts/codespaces.sh`; consulte `cat .runtime/server.log`.

Codespaces é ambiente de teste, não hospedagem 24/7. A aplicação não executa via GitHub Pages e o repositório não oferece uma VPS por si só. Encerre o Codespace quando não estiver usando para preservar sua cota.

## Publicar em uma VPS Linux

Use Ubuntu 24.04 LTS (x86-64 ou ARM64), Docker Engine + Compose v2, Git e uma VM com espaço suficiente para arquivos temporários. Para uso pessoal, 2 vCPUs e 2–4 GB de RAM são um ponto de partida; não exige GPU.

A aplicação só deve ser exposta com HTTPS e uma senha forte. A porta HTTP 8080 fica ligada apenas a loopback.

### 1. Instalação

**Instalação automatizada no Ubuntu 24.04:** acesse a VPS por SSH com o usuário padrão (por exemplo, ubuntu), crie o diretório e clone o repositório:

```bash
sudo apt-get update && sudo apt-get install -y git
sudo mkdir -p /opt/mp3conversor
sudo chown "$USER":"$USER" /opt/mp3conversor
git clone https://github.com/Marcelo-Preigschadt/mp3conversor.git /opt/mp3conversor
cd /opt/mp3conversor && bash scripts/bootstrap-vps.sh
```

O script instala Docker/Compose, gera a senha se não houver .env, sobe a aplicação e verifica a saúde. Mantém a porta presa a localhost. Se usar sudo com Docker, também use sudo nos comandos Docker posteriores; o deploy automático exige configurar previamente um usuário de deploy com as permissões adequadas.

**Alternativa manual:**

No SSH da VPS, após instalar Docker e Git:

```bash
sudo mkdir -p /opt/mp3conversor
sudo chown "$USER":"$USER" /opt/mp3conversor
git clone https://github.com/Marcelo-Preigschadt/mp3conversor.git /opt/mp3conversor
cd /opt/mp3conversor
cp .env.example .env
chmod 600 .env
# Gera senha aleatória sem colocá-la no histórico do shell.
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
nano .env
```

Preencha APP_PASSWORD com o valor aleatório. Não envie .env ao GitHub. O usuário da VPS precisa ter permissão para rodar Docker.

```bash
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8080/healthz
```

Para testar antes de publicar, no terminal do computador cliente execute `ssh -L 8080:127.0.0.1:8080 usuario@IP_DA_VPS` e acesse http://localhost:8080. Use o usuário lista e a senha configurada.

### 2. HTTPS e endereço web

Aponte um registro DNS A (e AAAA somente se configurado) do seu domínio para o IP da VPS. Abra as portas TCP 80 e 443 no firewall da VPS e do provedor. Não exponha 8080 nem permita acesso SSH por senha.

Edite .env, configure DOMAIN com o domínio real (sem https://) e COMPOSE_PROFILES=https. Depois:

```bash
docker compose up -d --build
docker compose logs -f caddy
```

Caddy solicita e renova o certificado TLS automaticamente, desde que o DNS, portas e emissão estejam disponíveis. Acesse https://SEU_DOMINIO e autentique-se.

Alternativamente, use um Cloudflare Tunnel autorizado apontando para http://127.0.0.1:8080, sem ativar o perfil HTTPS do Caddy.

### 3. Atualização manual por GitHub

```bash
cd /opt/mp3conversor
bash scripts/update-vps.sh
```

O restart encerra tarefas em processamento. Faça atualizações quando a fila estiver vazia.

### 4. Atualização automática por GitHub Actions

O workflow de deploy está desabilitado até você optar por habilitá-lo. No GitHub, em Settings → Secrets and variables → Actions, crie os secrets:

- VPS_HOST: endereço SSH da VPS.
- VPS_USER: usuário de deploy com acesso a /opt/mp3conversor e permissão Docker.
- VPS_SSH_KEY: chave SSH privada dedicada ao deploy; autorize a pública na VPS.
- VPS_KNOWN_HOSTS: chave pública de host SSH da VPS, conferida com a impressão digital fornecida pelo servidor.

Configure o environment `production` (recomendado: restringir à branch main e habilitar aprovações quando disponíveis). Crie a variável de repositório VPS_DEPLOY_ENABLED com o valor true. O workflow roda em atualizações de main e pode ser acionado manualmente. Não envie chaves privadas ao repositório.

## Operação

- Fila com um worker: evita várias conversões simultâneas sobrecarregando a máquina. MAX_ACTIVE controla o número de tarefas ativas/pendentes, não o número de músicas. Não há limite diário imposto pelo aplicativo.
- DISK_RESERVE_MB: reserva preventiva de disco (padrão 512 MB). O processamento pode falhar se o armazenamento físico acabar.
- JOB_TTL_SECONDS: prazo de retenção desde o último acesso (padrão 86400).
- PROCESS_TIMEOUT_SECONDS: prazo opcional de cada subprocesso; 0 desabilita o prazo fixo. As requisições remotas ainda possuem timeout de rede e retries limitados.
- O processo usa armazenamento temporário e estado de fila em memória. Reiniciar, recriar ou perder a VM interrompe e descarta as tarefas. Para execução multiusuário pública ou alta disponibilidade, é necessário adicionar autenticação por usuário, fila persistente e armazenamento separado.
- `/healthz` verifica FFmpeg, Python yt-dlp e o runtime JavaScript; não garante que o YouTube autorizará acesso daquele IP.
- Aba fechada não interrompe o worker; resultados de tarefas ativas podem ser retomados no mesmo navegador após recarregar, enquanto ainda estiverem retidos.

## Testes

```bash
python -m pip install -r requirements.txt httpx
python -m unittest discover -s tests -v
```

Os testes simulam a origem YouTube, verificam playlist de 700 faixas sem truncamento, seleção de IDs, autenticação, normalização de Mix, nomes e geram MP3/ZIP com FFmpeg real. Para validar download da origem, faça o teste manual com conteúdo autorizado **na VPS escolhida**, pois IPs e respostas podem variar.
