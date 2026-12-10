"""verify the gigglebitch api against a running server.

usage:  .venv/bin/python test_api.py [base_url] [demo_image]
defaults: http://127.0.0.1:8000, assets/demo-tower.webp (in this repo)

checks:
  - /health ok, 77 presets (69 file + 8 builtin), 29 effects
  - render demo image with 3 presets, png valid
  - same preset + seed twice -> byte-identical output
  - inline dsl render works
  - percentages: % on a float param renders byte-identical to the
    plain-float form; % on an int / out-of-range / with a space -> 400
  - all 77 shipped presets still parse with the new parser
  - bad dsl -> clean 400 with errors, no png
  - POST /presets saves a user preset, it lists under include=user,
    it renders, then the test preset is removed again
exit 0 on all pass, 1 on any failure. prints one line per check.
"""

import hashlib
import io
import json
import sys
from pathlib import Path

import httpx
from PIL import Image

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
HERE = Path(__file__).resolve().parent
DEMO = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "assets" / "demo-tower.webp"

failures = []


def check(name, ok, detail=""):
    print(f"{'pass' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        failures.append(name)


def png_ok(data: bytes) -> str:
    if not data.startswith(b"\x89PNG"):
        return "not a png"
    img = Image.open(io.BytesIO(data))
    img.load()
    return f"{img.format} {img.width}x{img.height}"


def main():
    demo = DEMO.read_bytes()
    print(f"base {BASE}  demo {DEMO} ({len(demo)} bytes)")

    # trust_env=False: localhost api calls must not go via any proxy
    # from the environment (httpx chokes on the sandbox proxy vars).
    with httpx.Client(base_url=BASE, timeout=120, trust_env=False) as c:
        r = c.get("/health")
        check("health", r.status_code == 200 and r.json().get("status") == "ok", r.text[:200])
        check("health: storage is sqlite, data_dir set",
              r.json().get("storage") == "sqlite" and bool(r.json().get("data_dir"))
              and isinstance(r.json().get("blobs"), int), r.text[:200])
        # auth reporting is truthful (Dec 5, 2026): a token gates
        # WRITES, not every post. ephemeral renders, /dsl/validate
        # and builder sessions (create/turn/reset/close) are public;
        # only preset/palette/library writes and builder /save need
        # the token. the old blanket "auth_required_for_posts" is gone.
        h = r.json()
        check("health: auth reported truthfully (no blanket flag)",
              "auth_required_for_posts" not in h
              and isinstance(h.get("auth_required_for_writes"), bool)
              and h.get("public_posts") == [
                  "POST /render (ephemeral only)", "POST /dsl/validate",
                  "POST /feedback",
                  "POST /builder/sessions", "POST /builder/sessions/{id}/turn",
                  "POST /builder/sessions/{id}/reset", "POST /builder/sessions/{id}/close"],
              str(h.get("auth_required_for_writes")) + " " + str(h.get("public_posts")))
        writes_gated = bool(h.get("auth_required_for_writes"))
        r = c.post("/dsl/validate", json={"dsl": "layer scanline bands 12 fade normal\n", "seed": 343})
        check("health: unauthenticated /dsl/validate is public",
              r.status_code == 200 and r.json().get("valid") is True, r.text[:200])
        r = c.get("/dsl/cheat-sheet")
        check("GET /dsl/cheat-sheet is public markdown, the full sheet",
              r.status_code == 200 and "text/markdown" in r.headers.get("content-type", "")
              and "## fades" in r.text and len(r.text) > 10000, r.text[:200])
        r = c.post("/render", data={"preset": "vhs_ghost", "seed": 343},
                   files={"image": ("demo-tower.webp", demo, "image/webp")})
        check("health: unauthenticated ephemeral render is public",
              r.status_code == 200 and r.headers.get("content-type", "").startswith("image/png"),
              r.text[:200])
        # builder sessions are public by design: create + close need
        # no token (turn is not exercised here — it calls the harness;
        # the live deploy check covers it). /save stays gated.
        r = c.post("/builder/sessions", data={"user_id": "100000000000000001"})
        sid = r.json().get("id") if r.status_code == 201 else None
        check("health: unauthenticated builder session create is public",
              r.status_code == 201 and bool(sid), r.text[:200])
        if sid:
            # /save stays gated — but only verifiable when a token is
            # set; with no token the gate is a no-op by design, and
            # attempting a save would create a stray preset.
            if writes_gated:
                r = c.post(f"/builder/sessions/{sid}/save",
                           json={"user_id": "100000000000000001", "name": "test-should-not-save"})
                check("health: unauthenticated builder save is gated (401)",
                      r.status_code == 401, r.text[:200])
            else:
                print("    (no api token set — save-gating check skipped)")
            r = c.post(f"/builder/sessions/{sid}/close",
                       json={"user_id": "100000000000000001"})
            check("health: unauthenticated builder close is public",
                  r.status_code == 200, r.text[:200])
        if writes_gated:
            r = c.post("/presets", json={"name": "test-should-not-save",
                                         "dsl": "layer scanline bands 12 fade normal\n"})
            check("health: unauthenticated preset write is gated (401)",
                  r.status_code == 401, r.text[:200])
        else:
            print("    (no api token set on this server — write-gating checks skipped)")

        r = c.get("/presets")
        presets = r.json().get("presets", []) if r.status_code == 200 else []
        check("presets count == 77", len(presets) == 77, f"got {len(presets)}")
        sources = {}
        for p in presets:
            sources[p["source"]] = sources.get(p["source"], 0) + 1
        check("preset sources 69 file + 8 builtin", sources.get("file") == 69 and sources.get("builtin") == 8, str(sources))

        r = c.get("/effects")
        effects = r.json().get("effects", []) if r.status_code == 200 else []
        check("effects count == 29", len(effects) == 29, f"got {len(effects)}")
        check("blends == 20", len(r.json().get("blends", [])) == 20, str(r.json().get("blends")))

        rendered = {}
        for preset in ("vhs_ghost", "apostle_static", "wet_socks"):
            r = c.post("/render", data={"preset": preset, "seed": 343},
                       files={"image": ("demo-tower.webp", demo, "image/webp")})
            ok = r.status_code == 200 and r.headers.get("content-type", "").startswith("image/png")
            detail = png_ok(r.content) if ok else r.text[:300]
            check(f"render {preset}", ok, detail)
            if ok:
                rendered[preset] = r.content
                check(f"render {preset} headers", r.headers.get("X-Giggle-Seed") == "343", str(dict(r.headers)))

        # byte-identical repeat
        r1 = c.post("/render", data={"preset": "vhs_ghost", "seed": 343},
                    files={"image": ("demo-tower.webp", demo, "image/webp")})
        r2 = c.post("/render", data={"preset": "vhs_ghost", "seed": 343},
                    files={"image": ("demo-tower.webp", demo, "image/webp")})
        h1, h2 = hashlib.sha256(r1.content).hexdigest(), hashlib.sha256(r2.content).hexdigest()
        check("repeat render byte-identical", r1.status_code == 200 and r2.status_code == 200 and h1 == h2,
              f"{h1[:16]} vs {h2[:16]}")
        # different seed should differ (sanity that seed actually does something)
        r3 = c.post("/render", data={"preset": "vhs_ghost", "seed": 344},
                    files={"image": ("demo-tower.webp", demo, "image/webp")})
        check("different seed differs", hashlib.sha256(r3.content).hexdigest() != h1, "")

        # inline dsl
        dsl = 'layer channel_shift amount 0.03 fade screen 0.8\nlayer scanline bands 10 fade normal'
        r = c.post("/render", data={"dsl": dsl, "seed": 7},
                   files={"image": ("demo-tower.webp", demo, "image/webp")})
        check("render inline dsl", r.status_code == 200, png_ok(r.content) if r.status_code == 200 else r.text[:300])

        # percentages: % on a float param means /100, checked against
        # the param's documented range; renders byte-identical to the
        # plain-float form at the same seed.
        def render_dsl(dsl_text, seed=7):
            return c.post("/render", data={"dsl": dsl_text, "seed": seed},
                          files={"image": ("demo-tower.webp", demo, "image/webp")})

        pct = render_dsl("layer feedback decay 60% fade normal\nlayer channel_shift amount 2% fade screen 80%\n")
        plain = render_dsl("layer feedback decay 0.6 fade normal\nlayer channel_shift amount 0.02 fade screen 0.8\n")
        check("render % dsl == plain-float dsl (byte-identical)",
              pct.status_code == 200 and plain.status_code == 200
              and hashlib.sha256(pct.content).hexdigest() == hashlib.sha256(plain.content).hexdigest(),
              f"{pct.status_code} vs {plain.status_code}")
        r = render_dsl("layer feedback decay 40%..80% fade normal\n")
        check("render range with % ends", r.status_code == 200,
              png_ok(r.content) if r.status_code == 200 else r.text[:200])
        r1 = render_dsl("layer feedback decay 40%..80% fade normal\n", seed=11)
        r2 = render_dsl("layer feedback decay 0.4..0.8 fade normal\n", seed=11)
        check("range with % == plain range (byte-identical)",
              r1.status_code == 200 and r2.status_code == 200
              and hashlib.sha256(r1.content).hexdigest() == hashlib.sha256(r2.content).hexdigest(), "")

        def check_bad(dsl_text, label):
            r = render_dsl(dsl_text)
            try:
                err = "; ".join(r.json().get("errors", []))
            except Exception:
                err = r.text[:200]
            check(f"% rejected: {label}", r.status_code == 400 and bool(err),
                  f"{r.status_code} {err[:160]}")

        check_bad('layer scanline bands 50% fade normal', "% on an int param")
        check_bad("layer feedback decay 150% fade normal\n", "150% out of range")
        check_bad("layer feedback decay 50 % fade normal\n", "% with a space")
        # Dec 4 range audit, applied: decay 90% is inside the new
        # 0-1 range, and plain floats are now checked against the
        # same table as % — 60% and 0.6 share a fate.
        r = render_dsl("layer feedback decay 90% fade normal\n")
        check("render decay 90% (inside new 0-1 range)", r.status_code == 200,
              png_ok(r.content) if r.status_code == 200 else r.text[:200])
        for dsl_text, label in [
            ("layer feedback decay 1.5 fade normal\n", "plain decay 1.5"),
            ("layer channel_shift amount 2 fade normal\n", "plain amount 2"),
            ("layer scanline bands 200 fade normal\n", "plain bands 200"),
            ("layer ascii cell 2 fade normal\n", "plain cell 2 (floor 4)"),
            ("layer voronoi_shatter cells 21 fade normal\n", "plain cells 21 (cap 20)"),
            ("layer bit_plane plane 8 fade normal\n", "plain plane 8"),
            ("layer moire angle 7 fade normal\n", "plain angle 7"),
            ("layer sine_warp wavelength 3000 fade normal\n", "plain wavelength 3000"),
            ("layer pixel_sort thresh 300 fade normal\n", "plain thresh 300"),
            ("layer scanline bands 8 fade screen 1.2\n", "plain blend opacity 1.2"),
        ]:
            check_bad(dsl_text, f"plain out of range: {label}")
        for dsl_text, label in [
            ("layer feedback decay 0 fade normal\n", "decay 0"),
            ("layer feedback decay 1 fade normal\n", "decay 1"),
            ("layer automata density 0 fade normal\n", "density 0"),
            ("layer automata density 100% fade normal\n", "density 100%"),
            ("layer scanline bands 1 fade normal\n", "bands 1"),
            ("layer scanline bands 100 fade normal\n", "bands 100"),
            ("layer ascii cell 4 fade normal\n", "cell 4"),
            ("layer bit_plane plane 7 fade normal\n", "plane 7"),
        ]:
            r = render_dsl(dsl_text)
            check(f"render extreme: {label}", r.status_code == 200,
                  png_ok(r.content) if r.status_code == 200 else r.text[:200])
        check_bad('layer moire freq 50% fade normal', "% on a frequency")
        check_bad('layer sine_warp wavelength 50% fade normal', "% on pixels")
        check_bad('layer pixel_sort thresh 50% fade normal', "% on a 0-255 thresh")
        check_bad('layer channel_shift amount 2% fade screen 150%', "blend opacity 150%")
        check_bad('layer ascii stochastic true% fade normal', "% on a bool")

        # regression: all 77 shipped presets still parse with the new parser
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).parent))
        from gigglebitch.dsl import compile_dsl
        bad_parse = []
        for p in presets:
            r = c.get(f"/presets/{p['name']}")
            dsl_text = r.json().get("dsl", "") if r.status_code == 200 else ""
            try:
                compile_dsl(dsl_text, 343)
            except Exception as e:  # noqa: BLE001 - collecting names
                bad_parse.append(f"{p['name']}: {e}")
        check("all 77 shipped presets still parse", not bad_parse, str(bad_parse))

        # bad dsl -> clean 400
        r = c.post("/render", data={"dsl": "layer not_a_real_effect amount 1 fade normal\n", "seed": 7},
                   files={"image": ("demo-tower.webp", demo, "image/webp")})
        try:
            body = r.json()
            err = "; ".join(body.get("errors", []))
        except Exception:
            body, err = {}, r.text[:200]
        check("bad dsl -> 400 with errors", r.status_code == 400 and bool(err), f"{r.status_code} {err[:200]}")

        # unknown preset -> 404
        r = c.post("/render", data={"preset": "no_such_preset", "seed": 7},
                   files={"image": ("demo-tower.webp", demo, "image/webp")})
        check("unknown preset -> 404", r.status_code == 404, str(r.status_code))

        # no pipeline -> 400
        r = c.post("/render", data={"seed": 7},
                   files={"image": ("demo-tower.webp", demo, "image/webp")})
        check("no pipeline -> 400", r.status_code == 400, str(r.status_code))

        # save a user preset, list it, render it, clean it up
        test_name = "test-preset-tacitus"
        r = c.post("/presets", json={"name": test_name, "dsl": dsl})
        check("save user preset -> 201", r.status_code == 201, r.text[:200])
        r = c.get("/presets", params={"include": "user"})
        names = [p["name"] for p in r.json().get("presets", [])]
        check("user preset listed under include=user", test_name in names, str(names))
        r = c.post("/render", data={"preset": test_name, "seed": 7},
                   files={"image": ("demo-tower.webp", demo, "image/webp")})
        check("render user preset", r.status_code == 200, png_ok(r.content) if r.status_code == 200 else r.text[:200])
        # cleanup: remove the test preset via the api (presets are sqlite now)
        r = c.delete("/presets/test-preset-tacitus")
        check("cleanup: test preset removed", r.status_code == 200, r.text[:200])

    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        raise SystemExit(1)
    print("all checks passed")


if __name__ == "__main__":
    main()
