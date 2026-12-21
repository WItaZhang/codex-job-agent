"""Mask contact fields on the rendered page and check top-layer evidence before saving a PNG."""

from io import BytesIO
from time import monotonic

from PIL import Image

from ..domain import InvariantError
from .redact import Redactor

# Runs in each frame for the screenshot blackout. One node per element under body (open shadow roots count as the
# host's text): its index, its parent's index, a CSS path to it and the text it shows. Inputs and selects stand for
# their value; a password's value is never taken.
CONTACT_JS = r"""() => {
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
  const nodes = [];
  // Paths start at body: Playwright's screenshot mask does not match selectors that start at the html element.
  const path = (el) => {
    const parts = [];
    for (let e = el; e && e !== document.body; e = e.parentElement) {
      let n = 1;
      for (let s = e.previousElementSibling; s; s = s.previousElementSibling) n++;
      parts.unshift(`:nth-child(${n})`);
    }
    return ["body", ...parts].join(" > ");
  };
  const walk = (el, parent, inDialog = false) => {
    const tag = el.tagName.toUpperCase();
    if (SKIP.has(tag)) return "";
    const style = getComputedStyle(el);
    if (style.display === "none") return "";
    const visible = style.visibility !== "hidden" && style.visibility !== "collapse";
    const i = nodes.length;
    const node = { i, parent, path: path(el), text: "" };
    // A fixed top-layer dialog can move out of a full-page capture when Chromium expands the viewport.
    // Keep its visible document coordinates for the screenshot only. Leave custom transforms alone.
    if (tag === "DIALOG" && el.matches(":modal") && visible && (scrollY || scrollX) &&
        style.position === "fixed" && style.transform === "none" && style.translate === "none") {
      const r = el.getBoundingClientRect();
      node.dialog = [r.left + scrollX, r.top + scrollY, r.width, r.height];
    }
    // The browser can omit a modal from a full-page capture even when the DOM reports it as visible.
    // Record document coordinates in screenshot pixels for the fields that will be blacked out.
    inDialog ||= tag === "DIALOG" && el.matches(":modal");
    if (inDialog && visible) {
      const r = el.getBoundingClientRect();
      if (r.width && r.height) {
        node.region = [r.x + scrollX, r.y + scrollY, r.width, r.height].map(n => n * devicePixelRatio);
      }
    }
    nodes.push(node);
    let text = "";
    if (tag === "INPUT" || tag === "TEXTAREA") {
      if (visible) {
        const value = (el.type || "").toLowerCase() === "password" ? "" : el.value;
        text = value || el.getAttribute("placeholder") || "";
      }
    } else if (tag === "SELECT") {
      if (visible) text = Array.from(el.selectedOptions || []).map((o) => o.text).join(" ");
    } else {
      // Aggregate the same rendered descendants we inspect. textContent also contains skipped scripts and
      // hidden metadata, which used to leave an unmatched secret on the form/body and black out everything.
      for (const c of el.childNodes) {
        if (c.nodeType === 3 && visible) text += c.data;
        else if (c.nodeType === 1) text += walk(c, i, inDialog);
      }
    }
    // Shadow content remains conservatively protected at its host (there is no light-DOM CSS path to it).
    if (el.shadowRoot) text += " " + (el.shadowRoot.textContent || "");
    node.text = text;
    return text;
  };
  if (!document.body) throw new Error("no body");
  walk(document.body, -1);
  return nodes;
}"""


def contact_paths(nodes, redactor: Redactor) -> list[str]:
    """CSS paths of the smallest elements showing a contact value (CONTACT_JS nodes): an element is blacked out when
    its text still holds a value after the text of its children that hold one is taken out."""
    if not isinstance(nodes, list):
        raise InvariantError("contact nodes must be a list")
    for n in nodes:
        if not (
            isinstance(n, dict)
            and isinstance(n.get("i"), int)
            and isinstance(n.get("parent"), int)
            and isinstance(n.get("path"), str)
            and isinstance(n.get("text"), str)
        ):
            raise InvariantError("contact node must have an index, a parent, a path and a text")

    def holds(text: str) -> bool:
        return redactor.mask(text) != text

    hit = [n for n in nodes if holds(n["text"])]
    children: dict[int, list[str]] = {}
    for n in hit:
        children.setdefault(n["parent"], []).append(n["text"])
    paths = []
    for n in hit:
        rest = n["text"]
        for text in children.get(n["i"], []):
            rest = rest.replace(text, " ", 1)
        if holds(rest):
            paths.append(n["path"])
    return paths


BLACK = (
    # A page's transitions can otherwise show intermediate colors even with !important.
    "transition: none !important;"
    "background: #000 !important; color: #000 !important; -webkit-text-fill-color: #000 !important;"
    " border-color: #000 !important; text-shadow: none !important; caret-color: transparent !important;"
)


def blackout_css(paths: list[str]) -> str:
    """A stylesheet painting the given elements, their contents and placeholders black. Styling the element itself
    follows it wherever it is drawn: an overlay on the page cannot cover a modal <dialog>, which sits in the
    browser's top layer above everything else."""
    return "\n".join(f"{p}, {p} *, {p}::placeholder {{ {BLACK} }}" for p in paths)


def _capture_style(nodes: list[dict], paths: list[str]) -> str | None:
    styles = [blackout_css(paths)]
    for node in nodes:
        if "dialog" in node:
            x, y, width, height = map(float, node["dialog"])
            styles.append(
                f"{node['path']}:modal {{ position: absolute !important; box-sizing: border-box !important; "
                f"inset: {y}px auto auto {x}px !important; margin: 0 !important; "
                f"width: {width}px !important; height: {height}px !important; transition: none !important; }}"
            )
    return "\n".join(styles) or None


def _painted(png: bytes, regions: list[list[float]]) -> bool:
    """Check the middle of each visible mask, clear of rounded edges and antialiasing."""
    with Image.open(BytesIO(png), formats=["PNG"]) as image:
        for x, y, width, height in regions:
            left, top = int(x + width * 0.2), int(y + height * 0.3)
            right, bottom = int(x + width * 0.8), int(y + height * 0.7)
            if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
                return False
            patch = image.crop((left, top, right, bottom)).convert("RGB")
            if patch.getbbox() is not None:  # any non-black pixel
                return False
    return True


def _capture_page(page, nodes, paths, deadline) -> tuple[bytes | None, str]:
    style = _capture_style(nodes, paths)
    regions = [n["region"] for n in nodes if "region" in n and n["path"] in paths]
    if not regions:
        return page.screenshot(full_page=True, style=style), ""

    # Chromium can return the backdrop without the dialog during composition. Retry only
    # a read of the same page, within the original rendering budget. Never write a failed frame.
    for attempt in range(3):
        if attempt and (page.main_frame.evaluate(CONTACT_JS) != nodes or len(page.frames) != 1):
            return None, "页面在截图前变了"
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        png = page.screenshot(full_page=True, style=style, timeout=remaining * 1000)
        if _painted(png, regions):
            return png, ""
    return None, "无法确认弹窗里的联系方式已遮挡"


def capture(page, redactor: Redactor, hide=(), *, render_seconds: float) -> tuple[bytes | None, str]:
    """A full-page screenshot with every element showing a contact value, and every field at `hide` ((frame, path)
    of the fields matched to a contact entry), painted black for the shot only (Playwright adds the stylesheet for
    the shot and takes it away; the page is left as it is), or None and why when that cannot be done."""
    if getattr(redactor, "sensitive_handoff", False):
        return None, "email-code handoff: screenshot withheld"
    try:
        if any(frame != 0 for frame, _ in hide):
            return None, "子框架里有对到联系方式的栏，涂不到"
        deadline = monotonic() + render_seconds
        # A newly shown/scrolled top-layer dialog can have valid DOM geometry before
        # Chromium has painted it. Cross a rendering opportunity without scrolling,
        # focusing, changing the DOM, or replacing the existing full-page capture.
        try:
            ready = page.wait_for_function(
                "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))",
                timeout=render_seconds * 1000,
            )
            ready.dispose()
        except Exception as exc:  # noqa: BLE001 - rendering failure is distinct from masking
            return None, f"渲染未就绪（{type(exc).__name__}）"
        nodes = page.main_frame.evaluate(CONTACT_JS)
        paths = contact_paths(nodes, redactor)
        paths += [path for _, path in hide if path and path not in paths]
        for frame in page.frames[1:]:
            if contact_paths(frame.evaluate(CONTACT_JS), redactor):
                return None, "子框架里有联系方式，涂不到"
        if any(page.locator(path).count() != 1 for path in paths):  # the page changed under us
            return None, "页面在截图前变了"
        return _capture_page(page, nodes, paths, deadline)
    except Exception as exc:  # noqa: BLE001 - no blackout, no screenshot
        return None, type(exc).__name__
