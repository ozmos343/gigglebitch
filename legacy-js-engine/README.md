# legacy js engine — retained, not the renderer anymore

`index.html` here is a copy of the gigglebitch browser engine as it
stood on 2026-12-04 (`~/workspace/vercel-apps/gigglebitch/index.html`).

oz chose the python gigglebitch engine as canonical on 2026-12-04. the web
frontend is to switch to this api, so the python engine is what renders
from now on. the js engine is kept here for reference only — its
effect list, param specs, and preset texts were the reference for the
api's `/effects` and `/presets` endpoints, and for checking that the
python presets still read sensibly.

do not delete the web frontend in `~/workspace/vercel-apps/gigglebitch/`
— that is a separate project; this copy is just the retained renderer.

known difference, on the record: the js engine and the python engine
are close dialects, not pixel-identical (different rngs, different
jpeg/ascii handling). oz confirmed 2026-12-04 that no preexisting art
he knows of was made with the js engine, so switching dialects is fine.
