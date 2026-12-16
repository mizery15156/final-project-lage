# PlayCourt

Sports court and liga booking (Flask + SQLite) with a 3D pickleball court tour.

## Project layout

```
app.py                      the whole website (Flask)
test_playcourt.py           automated tests  (python -m unittest test_playcourt)
requirements.txt            website dependencies (flask, gunicorn)  <- Render uses this file
requirements-desktop.txt    optional: only for showcase.py
showcase.py                 optional desktop 3D viewer (not used by the website)
static/models/tickleballs.glb   the 3D court, served at /static/models/tickleballs.glb
```

`tickleballs.stl` is the same geometry without textures (78 MB). The website does not need it, so it is ignored by git.

## Run locally

    pip install -r requirements.txt
    python app.py --demo          # then open http://127.0.0.1:5000  and  /showcase

## 3D court tour

The page `/showcase` uses Google's `<model-viewer>` (loaded from ajax.googleapis.com) and the GLB above.
Only that page gets a wider Content-Security-Policy; every other page stays strict.
The model is about 48 MB (1.5 million triangles), so it is a dedicated page and not loaded on the home page.

## Email confirmation (sign-up link, forgot password)

When email is set up, signing up sends a confirmation link and the account works only after the link is opened (24 hours).
"Forgot password" also emails a reset link (60 minutes, one use). When email is NOT set up, nothing changes: no confirmation is
needed and sign-up shows the recovery code, so local testing still works. Accounts made before this feature count as confirmed.

Render's free plan blocks SMTP ports, so the default sender uses Brevo's HTTPS API, which works on any plan.

1. Make a free Brevo account, add and verify a sender address, and create an API key.
2. Add these environment variables (Render: Environment tab), then redeploy:

| Name | Value |
|---|---|
| `BREVO_API_KEY` | the API key from Brevo |
| `PLAYCOURT_MAIL_FROM` | the sender address you verified in Brevo |
| `PLAYCOURT_BASE_URL` | your public address, e.g. `https://your-app.onrender.com` (no trailing slash) |

`PLAYCOURT_BASE_URL` is required: links in emails are built from it and never from the browser's Host header.
Optional: `PLAYCOURT_MAIL_NAME` (sender name). To use plain SMTP instead (paid Render plans, ports 465/587), set
`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` with `PLAYCOURT_MAIL_FROM` and leave `BREVO_API_KEY` empty.
The server log says at start-up whether email is on. The admin dashboard warns when it is off and has a "Confirm email" button for stuck accounts.

## Deploy on Render

Build command: `pip install -r requirements.txt`
Start command: `gunicorn app:app --workers 1 --threads 4`
Environment: `SECRET_KEY`, `PLAYCOURT_DB=/var/data/playcourt.db` (with a persistent disk mounted at `/var/data`), `PLAYCOURT_ADMIN_PASSWORD`, `PLAYCOURT_HTTPS=1`.
