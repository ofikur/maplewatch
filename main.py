import base64, json, gzip, httpx, re
from urllib.parse import urlparse, parse_qs, quote_plus
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="MapleWatch API", version="1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", 
    "Referer": "https://www.miruro.online/"
}

MIRURO_PIPE_URL = "https://www.miruro.online/api/secure/pipe"

def _translate_id(encoded_id: str) -> str:
    try:
        decoded = base64.urlsafe_b64decode(encoded_id + '=' * (4 - len(encoded_id) % 4)).decode()
        if ':' in decoded:
            return decoded
        return encoded_id
    except Exception:
        return encoded_id

def _deep_translate(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == 'id' and isinstance(value, str):
                obj[key] = _translate_id(value)
            elif isinstance(value, (dict, list)):
                _deep_translate(value)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _deep_translate(item)

def _decode_pipe_response(encoded_str: str) -> dict:
    try:
        encoded_str += '=' * (4 - len(encoded_str) % 4)
        compressed = base64.urlsafe_b64decode(encoded_str)
        return json.loads(gzip.decompress(compressed).decode('utf-8'))
    except Exception:
        raise ValueError("Failed to decode pipe response")

def _encode_pipe_request(payload: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip('=')

def _inject_source_slugs(data: dict, anilist_id: int):
    providers = data.get("providers", {})
    for provider_name, provider_data in providers.items():
        if not isinstance(provider_data, dict):
            continue
        episodes = provider_data.get("episodes", {})
        if not isinstance(episodes, dict):
            if isinstance(episodes, list):
                provider_data["episodes"] = {"sub": episodes}
                episodes = provider_data["episodes"]
            else:
                continue
        for category, ep_list in episodes.items():
            if not isinstance(ep_list, list):
                continue
            for ep in ep_list:
                if not isinstance(ep, dict):
                    continue
                if "id" in ep and "number" in ep:
                    orig_id = ep["id"]
                    prefix = orig_id.split(":")[0] if ":" in orig_id else orig_id
                    ep["id"] = f"watch/{provider_name}/{anilist_id}/{category}/{prefix}-{ep['number']}"
    return data

async def _fetch_raw_episodes(anilist_id: int) -> dict:
    payload = {
        "path": "episodes",
        "method": "GET",
        "query": {"anilistId": anilist_id},
        "body": None,
        "version": "0.1.0",
    }
    encoded_req = _encode_pipe_request(payload)
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{MIRURO_PIPE_URL}?e={encoded_req}", headers=HEADERS)
        if res.status_code != 200:
            raise HTTPException(status_code=res.status_code, detail="Pipe request failed")
        data = _decode_pipe_response(res.text.strip())
        _deep_translate(data)
        return data


async def get_title_from_anilist(anilist_id: int) -> str:
    query = """
    query ($id: Int) {
        Media(id: $id, type: ANIME) {
            title { romaji english }
        }
    }
    """
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            res = await client.post("https://graphql.anilist.co", json={"query": query, "variables": {"id": anilist_id}})
            data = res.json()
            title = data.get("data", {}).get("Media", {}).get("title", {})
            return title.get("english") or title.get("romaji") or ""
        except Exception:
            return ""

async def scrape_yoredesu(title: str) -> list:
    if not title: return []
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            search_url = f"https://yoredesu.blogspot.com/search?q={quote_plus(title)}"
            res = await client.get(search_url)
            
            post_match = re.search(r'href=["\'](https://yoredesu\.blogspot\.com/\d{4}/\d{2}/[^"\']+\.html)["\']', res.text)
            if not post_match:
                return []
            post_url = post_match.group(1)
            
            # 2. Open that post page
            post_res = await client.get(post_url)
            
            links = re.findall(r'href=["\']([^"\']*type=single(?:&amp;|&)link=[^"\']+)["\']', post_res.text)
            
            episodes = []
            seen = set()
            ep_num = 1
            for link in links:
                link = link.replace("&amp;", "&")
                parsed = urlparse(link)
                qs = parse_qs(parsed.query)
                encoded_link = qs.get("link", [""])[0]
                
                if encoded_link and encoded_link not in seen:
                    seen.add(encoded_link)
                    episodes.append({
                        "id": f"eps:{encoded_link}",
                        "number": ep_num,
                        "title": f"Episode {ep_num} (Indo Sub)",
                        "image": "",
                        "description": "Indo Sub by AnimeIndo/Yoredesu",
                        "filler": False
                    })
                    ep_num += 1
            return episodes
    except Exception as e:
        print(f"Scrape Error: {e}")
        return []


@app.get("/", response_class=JSONResponse)
async def home():
    return {
        "status": "Online", 
        "message": "MapleWatch API is running!"
    }

@app.get("/episodes/{anilist_id}")
async def get_episodes(anilist_id: int):
    try:
        data = await _fetch_raw_episodes(anilist_id)
    except Exception:
        data = {"providers": {}}

    anime_title = await get_title_from_anilist(anilist_id)
    indo_eps = await scrape_yoredesu(anime_title)
    if indo_eps:
        if "providers" not in data:
            data["providers"] = {}
        data["providers"]["animeindo"] = {
            "episodes": {
                "indo": indo_eps
            }
        }
        
    return _inject_source_slugs(data, anilist_id)

@app.get("/sources")
async def get_sources(
    episodeId: str = Query(..., description="Raw episode ID from /episodes"),
    provider: str = Query(..., description="Provider: kiwi, arc, zoro, etc."),
    anilistId: int = Query(..., description="AniList ID"),
    category: str = Query("sub", description="sub or dub"),
):
    enc_id = base64.urlsafe_b64encode(episodeId.encode()).decode().rstrip('=')
    payload = {
        "path": "sources",
        "method": "GET",
        "query": {
            "episodeId": enc_id,
            "provider": provider,
            "category": category,
            "anilistId": anilistId,
        },
        "body": None,
        "version": "0.1.0",
    }
    encoded_req = _encode_pipe_request(payload)
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{MIRURO_PIPE_URL}?e={encoded_req}", headers=HEADERS)
        if res.status_code != 200:
            raise HTTPException(status_code=res.status_code, detail="Pipe request failed")
        return _decode_pipe_response(res.text.strip())

@app.get("/watch/{provider}/{anilist_id}/{category}/{slug}")
async def get_watch_sources(provider: str, anilist_id: int, category: str, slug: str):
    
    if provider == "animeindo":
        anime_title = await get_title_from_anilist(anilist_id)
        indo_eps = await scrape_yoredesu(anime_title)
        
        ep_num_str = slug.split("-")[-1]
        target_ep = next((ep for ep in indo_eps if str(ep["number"]) == ep_num_str), None)
        
        if not target_ep:
            raise HTTPException(status_code=404, detail=f"Indo episode slug '{slug}' not found")
            
        encoded_link = target_ep["id"].split(":", 1)[1]
        try:
            encoded_link += "=" * ((4 - len(encoded_link) % 4) % 4)
            decoded_url = base64.b64decode(encoded_link).decode('utf-8')
        except Exception:
            raise HTTPException(status_code=500, detail="Failed to decode Base64 video link")
            
        return {
            "streams": [
                {
                    "url": decoded_url,
                    "type": "mp4" if ".mp4" in decoded_url.lower() else "hls",
                    "server": "AnimeIndo",
                    "referer": "https://yoredesu.blogspot.com/"
                }
            ],
            "subtitles": [],
            "intro": {"start": 0, "end": 0},
            "outro": {"start": 0, "end": 0}
        }

    data = await _fetch_raw_episodes(anilist_id)
    prov_data = data.get("providers", {}).get(provider, {})
    ep_list = prov_data.get("episodes", {}).get(category, [])
    
    target_id = None
    for ep in ep_list:
        orig_id = ep.get("id", "")
        prefix = orig_id.split(":")[0] if ":" in orig_id else orig_id
        generated = f"{prefix}-{ep.get('number')}"
        if generated == slug:
            target_id = orig_id
            break
            
    if not target_id:
        raise HTTPException(status_code=404, detail=f"Episode slug '{slug}' not found for provider {provider}")
        
    return await get_sources(episodeId=target_id, provider=provider, anilistId=anilist_id, category=category)