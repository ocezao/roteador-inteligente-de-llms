import os
import uvicorn

def load_dotenv(path: str = ".env"):
    """Lightweight .env loader — zero external dependencies."""
    env_path = os.path.join(os.path.dirname(__file__), path)
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            eq = line.find("=")
            if eq > 0:
                key = line[:eq].strip()
                val = line[eq + 1:].strip()
                if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                    val = val[1:-1]
                os.environ.setdefault(key, val)

if __name__ == "__main__":
    load_dotenv()
    print("Roteador inteligente de LLMs — http://127.0.0.1:8000/docs")
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=False)
