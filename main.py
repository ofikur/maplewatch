import base64, json, gzip, httpx, os
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv()

app = FastAPI(title="Miruro Watch API", version="1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://www.miruro.online/"
}
MIRURO_PIPE_URL = "https://www.miruro.online/api/secure/pipe"

def _encode_pipe_request(payload: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip('=')

def _decode_pipe_response(encoded_str: str) -> dict:
    try:
        encoded_str += '=' * (4 - len(encoded_str) % 4)
        compressed = base64.urlsafe_b64decode(encoded_str)
        return json.loads(gzip.decompress(compressed).decode('utf-8'))
    except Exception:
        raise ValueError("Failed to decode pipe response")

def _translate_id(encoded_id: str) -> str:
    try:
        decoded = base64.urlsafe_b64decode(encoded_id + '=' * (4 - len(encoded_id) % 4)).decode()
        return decoded if ':' in decoded else encoded_id
    except:
        return encoded_id

def _deep_translate(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == 'id' and isinstance(value, str):
                obj[key] = _translate_id(value)
            elif isinstance(value, (dict, list)): _deep_translate(value)
    elif isinstance(obj, list):
        for item in obj: _deep_translate(item)

def _inject_source_slugs(data: dict, anilist_id: int):
    providers = data.get("providers", {})
    for provider_name, provider_data in providers.items():
        if not isinstance(provider_data, dict): continue
        episodes = provider_data.get("episodes", {})
        if isinstance(episodes, list):
            provider_data["episodes"] = {"sub": episodes}
            episodes = provider_data["episodes"]
        if not isinstance(episodes, dict): continue
        for category, ep_list in episodes.items():
            for ep in ep_list:
                if "id" in ep and "number" in ep:
                    orig_id = ep["id"]
                    prefix = orig_id.split(":")[0] if ":" in orig_id else orig_id
                    ep["id"] = f"watch/{provider_name}/{anilist_id}/{category}/{prefix}-{ep['number']}"
    return data

async def _fetch_raw_episodes(anilist_id: int) -> dict:
    payload = {"path": "episodes", "method": "GET", "query": {"anilistId": anilist_id}, "body": None, "version": "0.1.0"}
    encoded_req = _encode_pipe_request(payload)
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{MIRURO_PIPE_URL}?e={encoded_req}", headers=HEADERS)
        if res.status_code != 200: raise HTTPException(status_code=res.status_code, detail="Pipe failed")
        data = _decode_pipe_response(res.text.strip())
        _deep_translate(data)
        return data

@app.get("/")
async def health():
    return {"status": "Watcher Engine Online 🚀"}

@app.get("/episodes/{anilist_id}")
async def get_episodes(anilist_id: int):
    data = await _fetch_raw_episodes(anilist_id)
    return _inject_source_slugs(data, anilist_id)

@app.get("/sources")
async def get_sources(
    episodeId: str = Query(...),
    provider: str = Query(...),
    anilistId: int = Query(...),
    category: str = Query("sub")
):
    enc_id = base64.urlsafe_b64encode(episodeId.encode()).decode().rstrip('=')
    payload = {
        "path": "sources", "method": "GET", 
        "query": {"episodeId": enc_id, "provider": provider, "category": category, "anilistId": anilistId},
        "body": None, "version": "0.1.0"
    }
    encoded_req = _encode_pipe_request(payload)
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{MIRURO_PIPE_URL}?e={encoded_req}", headers=HEADERS)
        if res.status_code != 200: raise HTTPException(status_code=res.status_code, detail="Sources failed")
        return _decode_pipe_response(res.text.strip())

@app.get("/watch/{provider}/{anilist_id}/{category}/{slug}")
async def get_watch_sources(provider: str, anilist_id: int, category: str, slug: str):
    data = await _fetch_raw_episodes(anilist_id)
    ep_list = data.get("providers", {}).get(provider, {}).get("episodes", {}).get(category, [])
    
    target_id = next((ep["id"] for ep in ep_list if f"{ep['id'].split(':')[0] if ':' in ep['id'] else ep['id']}-{ep['number']}" == slug), None)
            
    if not target_id:
        raise HTTPException(status_code=404, detail="Episode slug not found")
        
    return await get_sources(episodeId=target_id, provider=provider, anilistId=anilist_id, category=category)