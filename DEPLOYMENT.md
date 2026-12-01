# 🚀 Deployment Guide: AI Answer Sheet Auto-Grader

This application is built with Streamlit and Python. You can deploy it to the web using several free and cloud-hosted platforms.

---

## ⚠️ Read first: security, privacy & data persistence

Answer sheets, names and marks are **students' personal data** (India's DPDP Act, 2023).

1. **Always set `APP_PASSWORD`** (env var or Streamlit secret). Without it the app refuses to start,
   unless `ALLOW_NO_PASSWORD=1` is set — use that only on your own laptop.
   ```toml
   # .streamlit/secrets.toml  (or the platform's "Secrets" settings)
   APP_PASSWORD = "a-long-random-password"
   ANTHROPIC_API_KEY = "sk-ant-..."
   ```
   For individual faculty accounts, put the app behind your university SSO, or use Streamlit's
   built-in OIDC login (`st.login`) instead of the shared password.
2. **Data persistence:** the app stores everything in SQLite at `data/grader.db`.
   On **Streamlit Community Cloud, Render free tier and Hugging Face Spaces the disk is wiped on
   every restart/redeploy**, so saved exams and review decisions are lost. For real use, either
   - run it on a university server / VM (Docker option below) with `data/` on a persistent volume, or
   - mount a persistent disk (Render paid disk, HF persistent storage) at `/app/data`.
   Back up `data/grader.db` regularly.
3. **Prefer a university-controlled host** over public free hosting, and get approval from the
   university for sending scanned scripts to the AI provider (Anthropic / Google). Use roll numbers
   (not names) as PDF file names — the file name is the student ID in the app.
4. Free public URLs (`*.streamlit.app`, `*.hf.space`) are discoverable — the password is the only
   protection, so keep it strong and rotate it each semester.

---

## 🌟 Option 1: Streamlit Community Cloud (Recommended — 100% Free)

Streamlit Community Cloud is the easiest, fastest, and completely free way to host Streamlit web applications with a public `https://...streamlit.app` link.

### Step 1: Push your code to GitHub
1. Open terminal and navigate to your project directory:
   ```bash
   cd /Users/bhavinhya.rao/.gemini/antigravity/scratch/answer-sheet-grader
   ```
2. Initialize git and commit your files:
   ```bash
   git init
   git add .
   git commit -m "Initial commit of AI Answer Sheet Grader"
   ```
3. Create a new repository on [GitHub](https://github.com/new) (e.g. `answer-sheet-grader`).
4. Link and push to GitHub:
   ```bash
   git branch -M main
   git remote add origin https://github.com/<YOUR_GITHUB_USERNAME>/answer-sheet-grader.git
   git push -u origin main
   ```

### Step 2: Deploy on Streamlit Cloud
1. Go to **[share.streamlit.io](https://share.streamlit.io/)** and sign in with your GitHub account.
2. Click **"New app"**.
3. Choose your repository: `<YOUR_GITHUB_USERNAME>/answer-sheet-grader`.
4. Branch: `main`.
5. Main file path: `app.py`.
6. Click **"Deploy!"**.

### Step 3: Configure Cloud Secrets (Required for Security & Persistence)
1. In your app dashboard on Streamlit Cloud, click the three dots (`...`) in the corner and select **Settings > Secrets**.
2. Paste your configuration:
   ```toml
   # Access Control (required on any shared/cloud deployment)
   APP_PASSWORD = "replace-with-a-strong-password"

   # Persistent Cloud Database (recommended — SQLite on ephemeral containers resets on reboot)
   DATABASE_URL = "postgresql://user:password@host:5432/dbname?sslmode=require"

   # AI Keys (set at least one)
   ANTHROPIC_API_KEY = "sk-ant-api03-..."
   GEMINI_API_KEY = "AIzaSy..."

   # Optional: University OIDC / SSO (replaces APP_PASSWORD when configured; uses st.login)
   # [auth]
   # redirect_uri = "https://your-app.streamlit.app/oauth2callback"
   # cookie_secret = "long-random-32-byte-secret"
   # client_id = "your-oidc-client-id"
   # client_secret = "your-oidc-client-secret"
   # server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
   ```
3. Click **Save**. The app will automatically connect to PostgreSQL and enforce authentication.

> **Note on Security & DPDP Compliance:** Your local `.env` and `.streamlit/secrets.toml` files are excluded by `.gitignore`. Enable **DPDP Privacy Mode** under *Grading settings* to mask the top name header of Page 1 before sending images to cloud APIs, and name uploaded PDFs by roll number rather than student name.

---

## ⚡ Option 2: Render.com (Free Web Service)

Render provides free hosting for web services directly from GitHub.

1. Sign up on **[render.com](https://render.com/)**.
2. Click **"New +"** > **"Web Service"**.
3. Connect your GitHub repository.
4. Set the following settings:
   - **Environment**: `Python 3`
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `streamlit run app.py --server.port=$PORT --server.address=0.0.0.0`
5. Under **Environment Variables**, add:
   - `GEMINI_API_KEY`: `<Your Gemini API Key>`
6. Click **"Create Web Service"**.

---

## 🤗 Option 3: Hugging Face Spaces (Free)

1. Go to **[huggingface.co/spaces](https://huggingface.co/spaces)** and click **"Create new Space"**.
2. Space name: `answer-sheet-grader`.
3. Space SDK: **Streamlit**.
4. Push your repository files to the Hugging Face Git remote.
5. In **Settings > Variables and secrets**, add `GEMINI_API_KEY`.

---

## 🐳 Option 4: Docker / Self-Hosted VPS / Cloud Run

The project includes a ready-to-use production `Dockerfile`.

### Build and Run locally or on VPS:
```bash
# Build the Docker image
docker build -t answer-sheet-grader .

# Run the container (accessible at http://localhost:8501)
# Keep the database on a persistent volume and set a password:
#   docker run -p 8501:8501 -v $(pwd)/data:/app/data -e APP_PASSWORD=... -e ANTHROPIC_API_KEY=... answer-sheet-grader
docker run -d -p 8501:8501 -e GEMINI_API_KEY="your-api-key" answer-sheet-grader
```

### Deploy to Google Cloud Run:
```bash
gcloud run deploy answer-sheet-grader \
  --source . \
  --platform managed \
  --region us-central1 \
  --allow-unauthenticated \
  --port 8501 \
  --set-env-vars GEMINI_API_KEY="your-api-key"
```
