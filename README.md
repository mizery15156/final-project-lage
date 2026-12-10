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

## Email verification code (sign-up)

Signing up is two steps: the form, then a 6-digit code sent by email (valid 10 minutes, 5 tries, "send a new code" every 60 seconds).
The account is only created after the code is correct.

Set these environment variables so the email is really sent (example for Gmail with an App Password):

    SMTP_HOST=smtp.gmail.com
    SMTP_PORT=587
    SMTP_USER=yourname@gmail.com
    SMTP_PASS=your-16-letter-app-password
    SMTP_FROM=PlayCourt <yourname@gmail.com>

If `SMTP_HOST` is not set (local testing), the code is printed in the terminal where `python app.py` is running instead.

## Deploy on Render

Build command: `pip install -r requirements.txt`
Start command: `gunicorn app:app --workers 1 --threads 4`
Environment: `SECRET_KEY`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`, `PLAYCOURT_DB=/var/data/playcourt.db` (with a persistent disk mounted at `/var/data`), `PLAYCOURT_ADMIN_PASSWORD`, `PLAYCOURT_HTTPS=1`.