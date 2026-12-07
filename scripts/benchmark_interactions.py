"""Isolated end-to-end measurements; never opens personal data or providers.
Run from checkout: uv run python scripts/benchmark_interactions.py --output /tmp/pmt-interactions.json
Requires already-installed Playwright engines. No browser/model downloads.
"""

# ruff: noqa: E402
import os

for key in list(os.environ):
    if key.startswith(("WATCHTRACKER_", "PMT_")):
        os.environ.pop(key)
import argparse
import io
import json
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "scripts"))
sys.path.insert(0, str(Path.cwd() / "tests"))
import httpx
from benchmark_desktop import _profile_settings, seed_profile
from conftest import FakeMetadata
from fastapi.responses import Response
from PIL import Image
from playwright.sync_api import sync_playwright
from sqlalchemy import update

from watchtracker.app import create_app
from watchtracker.authorization import LOCAL_USER_ID
from watchtracker.db import make_engine, make_session_factory
from watchtracker.desktop_runtime import ServerController
from watchtracker.models import CatalogItem, MediaList, MediaListItem, MediaListMembership
from watchtracker.services.secrets import SecretStore

original_async_send = httpx.AsyncClient.send


async def guard(self, request, *args, **kwargs):
    if request.url.host not in ("127.0.0.1", "localhost", "testserver"):
        raise httpx.ConnectError(
            "External requests disabled for synthetic research", request=request
        )
    return await original_async_send(self, request, *args, **kwargs)


httpx.AsyncClient.send = guard

instrument = """(() => {
 window.__research = {fetches:[], tasks:[], mutations:{}, frames:[]};
 const orig=window.fetch; window.fetch = async function(...args) {
  const u=String(args[0]?.url||args[0]); const row={url:u,start:performance.now(),method:args[1]?.method||'GET'};
  if(u.startsWith('/api/')) window.__research.fetches.push(row);
  try {const r=await orig.apply(this,args);row.end=performance.now();row.status=r.status;return r;}catch(e){row.end=performance.now();row.error=e.name;throw e;}
 };
 try {new PerformanceObserver(list=>{for(const e of list.getEntries()) window.__research.tasks.push({start:e.startTime,duration:e.duration});}).observe({type:'longtask',buffered:true});}catch(_){}
 let last=performance.now();function tick(t){window.__research.frames.push({start:last,gap:t-last}); if(window.__research.frames.length>5000)window.__research.frames.shift();last=t;requestAnimationFrame(tick);} requestAnimationFrame(tick);
 document.addEventListener('DOMContentLoaded',()=>{
 for(const id of ['library','music-content','rankings-list']){const root=document.getElementById(id);if(!root)continue;window.__research.mutations[id]={added:0,removed:0};new MutationObserver(records=>{for(const r of records){window.__research.mutations[id].added+=r.addedNodes.length;window.__research.mutations[id].removed+=r.removedNodes.length;}}).observe(root,{childList:true});}
 });
})()"""
summary = """start => {
 const r=window.__research; const requests=r.fetches.filter(x=>x.start>=start);
 const resources=performance.getEntriesByType('resource').filter(x=>x.startTime>=start);
 return {ms:performance.now()-start, api_count:requests.length, apis:requests.map(x=>({path:x.url.split('?')[0],ms:x.end?x.end-x.start:null,status:x.status})), decoded_bytes:resources.reduce((n,x)=>n+x.decodedBodySize,0), api_bytes:resources.filter(x=>new URL(x.name).pathname.startsWith('/api/')).reduce((n,x)=>n+x.decodedBodySize,0), nodes:document.querySelectorAll('*').length, dom:{...r.mutations}, long_tasks:r.tasks.filter(x=>x.start>=start), frame_gaps_over_50ms:r.frames.filter(x=>x.start>=start&&x.gap>50).map(x=>x.gap)};
}"""


def record(page, name, action, wait=None):
    start = page.evaluate("performance.now()")
    action()
    if wait:
        page.wait_for_function(wait, timeout=120000)
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(()=>resolve()))")
    data = page.evaluate(summary, start)
    data["api_counts"] = dict(Counter(x["path"] for x in data["apis"]))
    data["slow_apis"] = sorted(data.pop("apis"), key=lambda x: x["ms"] or 0, reverse=True)[:5]
    data["ms"] = round(data["ms"], 2)
    return name, data


parser = argparse.ArgumentParser()
parser.add_argument("--sizes", nargs="+", type=int, default=[500, 5000])
parser.add_argument("--engines", nargs="+", choices=["webkit", "chromium"], default=["webkit"])
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
all_results = []
for count in args.sizes:
    with tempfile.TemporaryDirectory(prefix="pmt-deep-review-") as td:
        root = Path(td)
        seed_profile(root, count)
        settings = _profile_settings(root)
        settings.release_scheduler_enabled = False
        engine = make_engine(settings.database_url)
        factory = make_session_factory(engine)
        with factory() as s:
            s.execute(
                update(CatalogItem).values(
                    poster_url="/research-art/" + CatalogItem.id + ".jpg",
                    provider_genres=["Drama"],
                )
            )
            group = MediaList(
                id="synthetic-review-list",
                user_id=LOCAL_USER_ID,
                name="Synthetic small list",
                pinned_to_navigation=True,
            )
            s.add(group)
            s.flush()
            s.add(
                MediaListMembership(
                    list_id=group.id,
                    user_id=LOCAL_USER_ID,
                    role="owner",
                    invited_by_user_id=LOCAL_USER_ID,
                )
            )
            for n in range(5):
                s.add(
                    MediaListItem(
                        list_id=group.id,
                        catalog_item_id=f"catalog-{n:08d}",
                        added_by_user_id=LOCAL_USER_ID,
                        position=n,
                    )
                )
            s.commit()
        engine.dispose()
        img = io.BytesIO()
        Image.new("RGB", (600, 900), "#467b8d").save(img, "JPEG")
        imgdata = img.getvalue()
        app = create_app(
            settings,
            metadata_service=FakeMetadata(),
            secret_store=SecretStore(settings, keyring_enabled=False),
        )

        @app.get("/research-art/{name}")
        def art(name: str, content=imgdata):
            return Response(
                content,
                media_type="image/jpeg",
                headers={"Cache-Control": "private, max-age=3600"},
            )

        server = ServerController(app, "127.0.0.1", 0)
        started = time.perf_counter()
        server.start()
        start_ms = (time.perf_counter() - started) * 1000
        try:
            with sync_playwright() as pw:
                for browser_name in args.engines:
                    browser = getattr(pw, browser_name).launch()
                    context = browser.new_context(viewport={"width": 1440, "height": 960})
                    page = context.new_page()
                    page.set_default_timeout(30000)
                    page.add_init_script(instrument)
                    page.route("https://**", lambda r: r.abort())
                    errors = []
                    page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                    base = f"http://127.0.0.1:{server.port}"
                    result = {
                        "entries_per_domain": count,
                        "engine": browser_name,
                        "server_start_ms": round(start_ms, 2),
                        "actions": {},
                    }
                    page.goto(base + "/?view=library", wait_until="domcontentloaded")
                    page.wait_for_function(
                        "() => typeof state !== 'undefined' && state.libraryLoaded && !state.libraryLoading"
                    )
                    page.wait_for_timeout(300)
                    result["initial"] = page.evaluate(summary, 0)
                    result["initial"]["resources"] = page.evaluate(
                        "performance.getEntriesByType('resource').filter(x=>new URL(x.name).pathname.startsWith('/static/')).map(x=>({path:new URL(x.name).pathname,ms:x.duration,bytes:x.decodedBodySize}))"
                    )
                    result["initial"]["api_counts"] = dict(
                        Counter(
                            x["url"].split("?")[0]
                            for x in page.evaluate("window.__research.fetches")
                        )
                    )
                    result["initial"].pop("apis")
                    for target in (2, 1):
                        k, d = record(
                            page,
                            f"screen_page_{target}",
                            lambda t=target, page=page: page.evaluate(
                                "t=>{state.page=t;loadLibrary()}", t
                            ),
                            "() => !state.libraryLoading",
                        )
                        result["actions"][k] = d
                    k, d = record(
                        page,
                        "detail_open",
                        lambda page=page: page.evaluate("openEntry('entry-00000000')"),
                        "() => document.querySelector('#entry-dialog').open && document.querySelector('#entry-dialog').getAttribute('aria-busy') === 'false'",
                    )
                    result["actions"][k] = d
                    page.evaluate("document.querySelector('#entry-dialog').close()")
                    k, d = record(
                        page,
                        "favorite",
                        lambda page=page: page.evaluate(
                            "document.querySelector('#library [data-favorite-toggle]').click()"
                        ),
                        "() => !document.querySelector('#library [data-favorite-toggle]').disabled",
                    )
                    result["actions"][k] = d
                    k, d = record(
                        page,
                        "settings_full_load",
                        lambda page=page: page.evaluate("openSettings()"),
                    )
                    result["actions"][k] = d
                    page.evaluate("switchView('library')")
                    k, d = record(
                        page,
                        "insights",
                        lambda page=page: page.evaluate("switchView('insights')"),
                        "() => document.querySelector('#insights-state').textContent === '' && document.querySelectorAll('#insights-content .skeleton-card').length===0",
                    )
                    result["actions"][k] = d
                    page.evaluate("switchView('library')")
                    k, d = record(
                        page,
                        "five_item_list",
                        lambda page=page: page.evaluate(
                            "() => {state.activeListId='synthetic-review-list';switchView('list_detail')}"
                        ),
                        "() => document.querySelector('#list-detail-library').getAttribute('aria-busy')==='false'",
                    )
                    result["actions"][k] = d
                    assert page.locator("#list-detail-library .entry-card").count() == 5, (
                        page.locator("#list-detail-state").inner_text()
                    )
                    page.evaluate("switchView('library')")
                    k, d = record(
                        page,
                        "rankings",
                        lambda page=page: page.evaluate("switchView('rankings')"),
                        "() => state.rankingsLoaded && document.querySelector('#rankings-list').getAttribute('aria-busy')==='false'",
                    )
                    result["actions"][k] = d
                    result["ranked_tiles"] = page.locator(
                        "#rankings-list .ranking-tile"
                    ).count()
                    result["rankings_repeats"] = []
                    for _ in range(3):
                        k, d = record(
                            page,
                            "rankings_again",
                            lambda page=page: page.evaluate("loadRankings()"),
                        )
                        result["rankings_repeats"].append(d)
                    page.evaluate("switchView('library')")
                    for domain in ("music", "books", "music"):
                        name = (
                            "switch_"
                            + domain
                            + ("_again" if "switch_" + domain in result["actions"] else "")
                        )
                        k, d = record(
                            page,
                            name,
                            lambda domain=domain, page=page: page.evaluate(
                                "domain=>window.PMTMusic.activate(domain)", domain
                            ),
                            "() => document.querySelector('#music-content').getAttribute('aria-busy')==='false' && document.querySelectorAll('#music-content .music-card').length>0",
                        )
                        result["actions"][k] = d
                    for target in (2, 1):
                        k, d = record(
                            page,
                            f"music_page_{target}",
                            lambda t=target, page=page: page.evaluate(
                                't=>document.querySelector(`#music-pagination button[data-page="${t}"]`).click()',
                                t,
                            ),
                            "() => document.querySelector('#music-content').getAttribute('aria-busy')==='false'",
                        )
                        result["actions"][k] = d
                    idle_start = page.evaluate("performance.now()")
                    page.wait_for_timeout(5000)
                    result["idle_5_seconds"] = page.evaluate(summary, idle_start)
                    result["errors"] = errors
                    all_results.append(result)
                    args.output.write_text(json.dumps(all_results, indent=2))
                    print(
                        json.dumps(
                            {
                                "done": browser_name,
                                "size": count,
                                "times": {k: v["ms"] for k, v in result["actions"].items()},
                                "errors": errors,
                            }
                        ),
                        flush=True,
                    )
                    context.close()
                    browser.close()
        finally:
            server.stop()
