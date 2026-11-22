# Personal Assistant Repository Guide

## Repository

- GitHub: `iahmedd-k/Personal-Assistant-OpenClaw`
- Branch: `main`
- Oracle host: `193.123.84.223`
- Oracle SSH user: `ubuntu`
- Oracle app directory: `/home/ubuntu/personal-assistant`
- Oracle container: `personal-assistant`
- Host loopback API: `127.0.0.1:8001`
- Container API: `127.0.0.1:8080`

## What not to commit

Never commit or publish:

- `.env`
- `data/*.json`
- `data/whatsapp_auth/`
- `data/whatsapp_auth_relink/`
- `gmail_cookies.json`
- WhatsApp state/auth files
- private keys or PEM files
- chat history or runtime logs
- AI provider keys or Google webhook URLs

Runtime configuration must remain on the Oracle host or in the local ignored files.
The relink auth directory is configured separately so pairing recovery never overwrites the existing WhatsApp auth files.

## Local validation

Run from the repository root:

```powershell
python -m unittest discover -s tests
python -m compileall -q app tests run.py main.py
node --check app/services/whatsapp_bridge.mjs
```

Do not deploy while tests are failing.

## Commit and push workflow

```powershell
git status
git add .
git diff --cached --stat
git diff --cached --check
git commit -m "Describe the change"
git push origin main
```

Review `git diff --cached --name-only` before every commit. Never stage `.env`, `data/`, key files, or credentials.

## Oracle deployment

Create a full server backup before deployment:

```powershell
$key="$env:USERPROFILE\.ssh\ssh-key-2026-10-03.key"
ssh -i $key -o IdentitiesOnly=yes ubuntu@193.123.84.223 `
  'stamp=$(date +%Y%m%d%H%M%S); cp -a /home/ubuntu/personal-assistant "/home/ubuntu/personal-assistant-full-backup-$stamp"; echo "$stamp"'
```

Transfer source without runtime secrets or persistent data:

```powershell
tar -czf "$env:TEMP\personal-assistant.tgz" `
  --exclude=.env --exclude=data --exclude=node_modules --exclude=__pycache__ --exclude=.venv --exclude=.git `
  -C "d:\Ahmed Dev\Projects\personal assistant openclaw\assistant" .

scp -i "$env:USERPROFILE\.ssh\ssh-key-2026-10-03.key" -o IdentitiesOnly=yes `
  "$env:TEMP\personal-assistant.tgz" ubuntu@193.123.84.223:/tmp/personal-assistant.tgz
```

Extract and rebuild only the assistant:

```bash
cd /home/ubuntu/personal-assistant
tar -xzf /tmp/personal-assistant.tgz -C .
docker compose up -d --build personal-assistant
```

Do not run `docker compose down`, delete `data/`, delete `data/whatsapp_auth/`, or restart FYP containers.

## Post-deployment verification

```bash
curl -fsS http://127.0.0.1:8001/health
curl -fsS http://127.0.0.1:8001/api/whatsapp/status
docker ps
```

Verify through `/api/chat`:

- Latest email: `CAN YOU TELL ME THE LATEST EMAIL`
- Email details: `WHAT IS IN THE EMAIL`
- Task: `add new task . read quran`
- Financial snapshot

For WhatsApp, send one real message and confirm the FastAPI webhook returns `200` and the bridge log contains `Reply delivered`.
