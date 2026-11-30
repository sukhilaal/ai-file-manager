# AI File Manager

A local-first file manager with a FastAPI backend, React web interface, Gemini function calling, SQLite metadata, and a persistent Chroma semantic index.

## Local setup

1. Install Python 3.10+ and Node.js 20+.
2. Create a virtual environment and install Python packages:

   ```powershell
   py -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env`. Set `ROOT_DIR` to the folder this application may manage. Create a key in [Google AI Studio](https://aistudio.google.com/apikey) and add it as `GEMINI_API_KEY` in `.env`.
4. Start the API in one terminal:

   ```powershell
   uvicorn api.main:app --reload --host 127.0.0.1 --port 8000
   ```

5. Start the website in another terminal:

   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

   Open the local URL printed by Vite (usually `http://127.0.0.1:5173`).

## Vercel website

The React interface can be deployed on Vercel as a static Vite site. Import this repository into Vercel and set the project **Root Directory** to `frontend`; Vercel will use `npm run build` and the `dist` output directory. The live interface talks to `http://127.0.0.1:8000` in the visitor's browser, so the FastAPI server must still be running locally on the same computer that opens the site. Vercel cannot access a visitor's local files from its cloud functions.

The shipped `.env.example` already allows the production Vercel origin. If you use a custom domain, add its exact origin to `CORS_ORIGINS` in your local `.env` and restart FastAPI. Do not bind FastAPI to a public network or deploy it as an unauthenticated cloud API; that would expose the configured file root.

Use **Upload file** in the website header to add a file to the folder currently open in the file explorer. New uploads never overwrite an existing file; a numbered suffix is added when a name is already in use. Uploads are limited to the configured extensions and `MAX_FILE_BYTES`.

**Live website:** [https://ai-file-manager-seven.vercel.app](https://ai-file-manager-seven.vercel.app)
**GitHub repository:** [sukhilaal/ai-file-manager](https://github.com/sukhilaal/ai-file-manager)

Keep the key only in `.env`; the React app calls FastAPI and never receives the secret. `.env` is ignored by Git. User prompts and tool requests go to Gemini. When the user asks the assistant to edit a text file, the current file text is sent to Gemini to draft the edit; image captioning also sends image bytes only when explicitly enabled.

## Configuration

| Variable | Purpose | Default |
| --- | --- | --- |
| `ROOT_DIR` | Only directory the app can browse or modify | `./managed_files` |
| `DATA_DIR` | SQLite and Chroma index location | `./.ai_file_manager_data` |
| `GEMINI_API_KEY` | Gemini API credential | unset |
| `GEMINI_MODEL` | Gemini model name | `gemini-3.8-flash` |
| `IMAGE_CAPTIONING` | Opt in to sending image bytes to Gemini for scene captions | `false` |
| `MAX_FILE_BYTES` | Maximum size accepted during upload and indexing | `52428800` |
| `ALLOWED_EXTENSIONS` | Comma-separated indexable extensions | See `.env.example` |

The first semantic-index operation may download Chroma's local ONNX embedding model files. Image scene captions are disabled unless `IMAGE_CAPTIONING=true`; when enabled, image data is sent to Gemini. Without captions, images are indexed with filename and available EXIF metadata.

## Safety behavior

- All file paths are resolved and checked against `ROOT_DIR`; symlinks escaping the root are rejected.
- Reads and indexing run directly. Rename/move, content replacement, and soft-delete actions first produce a preview in the browser.
- A pending preview expires after 10 minutes and can be used only once. The original file hash is checked again at confirmation.
- After confirmation, the original is copied to `.ai_file_manager_backup/`. Soft-deleted files are then moved into `.trash/`.
- The API binds to loopback by default. Do not expose it to a public network without adding authentication, CSRF defenses, and deployment-specific access controls; it can access the configured local files.

## Layout

```text
api/main.py       FastAPI endpoints for chat, uploads, browsing, previews, and confirmation
agent.py          Gemini tool selection and pending-action state
tools.py          Root-confined query, preview, backup, and mutation operations
indexer.py        SQLite and Chroma ingestion and semantic search
config.py         Environment settings and path sandbox
frontend/         React + Vite website
```
