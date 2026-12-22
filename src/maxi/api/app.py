from fastapi import FastAPI

app = FastAPI(title="Agent Maxi")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
