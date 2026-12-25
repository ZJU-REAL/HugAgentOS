"""What proactive messages already told the owner: the matters (refs) a summary names, by tag, title or
web address, kept in config["heartbeat"]["told"] so that no check raises them again too soon."""

import re
import time
from datetime import datetime

from personal_agent.constants import RETELL_SEC, TAG_ID, TAG_KINDS, TAG_LINE
from personal_agent.scheduling.proactive_state import mutate, settings

_TOLD_KEEP_SEC = 14 * 86400
_TOLD_MAX = 100
# News has its own share: web addresses never push the other matters out.
_NEWS_MAX = 40
_TOLD_SHOWN = 40
_MAX_TIMES = 3
# A summary this long after an audit was admitted still counts as that audit's.
_AUDIT_OPEN_SEC = 6 * 3600
# A tag that names a matter (constants.TAG_ID, TAG_KINDS say how models really write them).
_KNOWN_TAG = re.compile(
    r"^[ \t]*[(（][ \t]*(?:ref[ \t]*[:：]?[ \t]*(" + TAG_KINDS + "[:_]" + TAG_ID + ")"
    r"|((?:task|approval|run|chat|email|news):(?=[!-'*-~]*[\d_/])" + TAG_ID + ")"
    r"|(" + TAG_KINDS + r"_(?=[!-'*-~]*\d)" + TAG_ID + r"))[ \t]*[)）][ \t]*$",
    re.MULTILINE,
)
# "(ref: ...)" inside a sentence is a tag too. Other brackets inside a sentence are the model's prose.
_INLINE_TAG = re.compile(r"[ \t]*[(（][ \t]*ref[ \t]*[:：][^()（）\n]{0,300}[)）]")


def take_refs(text):
    """(text without its tags, the matters the tags name). No tag reaches the user.

    A tag that names a matter is taken as the model wrote it: the exact (kind:id) the platform gave, or
    a looser form such as (ref: <id>); remember_told resolves the loose ones against the leads of the
    check. A tag the model made up is removed and names nothing."""
    text, refs = text or "", []

    def drop(match):
        known = _KNOWN_TAG.match(match.group(0).strip())
        if known:
            refs.append(next(group for group in known.groups() if group).strip())
        return ""

    clean = _INLINE_TAG.sub(drop, TAG_LINE.sub(drop, text))
    if clean == text:
        return text.strip(), []
    return re.sub(r"\n{3,}", "\n\n", clean).strip(), refs


_REF_KINDS = ("task", "approval", "run", "chat", "email", "news")


def resolve_refs(refs, leads):
    """The refs to store for the tags of a summary. An exact ref of a known kind stays. A loose tag (an id
    without its kind, a chat without its time) becomes the lead that carries that id; one that matches
    no lead is dropped."""
    out = []
    for ref in refs:
        if ref in leads or ref.split(":", 1)[0] in ("email", "news"):
            out.append(ref)
            continue
        ident = ref.split(":", 1)[1] if ref.split(":", 1)[0] in _REF_KINDS and ":" in ref else ref
        ident = ident.split(":", 1)[0]
        matches = [lead for lead in leads if ident and ident in lead.split(":")]
        out += matches or ([ref] if ref.split(":", 1)[0] in _REF_KINDS else [])
    return list(dict.fromkeys(out))


def told_entries(hb, now):
    """The entries still kept: {"ref", "at", "times"}."""
    return [item for item in hb.get("told") or [] if now - item.get("at", 0) < _TOLD_KEEP_SEC]


def hidden_refs(hb, now):
    """Refs not to raise now: told within the last 3 days, or told 3 times already. News is told once."""
    return {
        item["ref"]
        for item in told_entries(hb, now)
        if now - item["at"] < RETELL_SEC
        or item.get("times", 1) >= _MAX_TIMES
        or item["ref"].startswith("news:")
    }


def named_refs(text, names):
    """The leads whose title the summary names. Models leave the tags out often enough that the tags
    alone cannot be what decides whether a matter was told. Only the title in its brackets counts, as
    the leads show it to the model (「title」): the bare words of a title are ordinary text. A title
    that several leads share names none of them."""
    names, text = names or {}, text or ""
    shared = {title for title in names.values() if list(names.values()).count(title) > 1}
    return [
        ref for ref, title in names.items() if title not in shared and "「" + title + "」" in text
    ]


_URL = re.compile(r"https?://[^\s<>\"'，。；、！？：（）【】《》「」]+")
_TRACKING = re.compile(r"^(?:utm_\w+|fbclid|gclid|spm)$", re.IGNORECASE)


def _addresses(text):
    """The web addresses in a text, as written, without the punctuation after them."""
    out = []
    for url in _URL.findall(text or ""):
        while url and (
            url[-1] in ".,;:!?'\"*_~]}>" or (url[-1] == ")" and url.count(")") > url.count("("))
        ):
            url = url[:-1]
        if len(url) > len("https://"):
            out.append(url)
    return out


def same_page(url):
    """One spelling for the addresses of one page: https, the host in lower case, no fragment, no
    tracking parameters, no slash at the end. The same news item comes back from a search with
    another spelling of its address; it is still the item the user already read."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return url[:300]
    if not parts.netloc:
        return url[:300]
    query = "&".join(
        pair
        for pair in parts.query.split("&")
        if pair and not _TRACKING.match(pair.split("=", 1)[0])
    )
    return (
        "https://" + parts.netloc.lower() + parts.path.rstrip("/") + ("?" + query if query else "")
    )[:300]


def news_ref(ref):
    """A ref with a news ref's address in its one spelling; any other ref unchanged."""
    return "news:" + same_page(ref[5:]) if ref.startswith("news:") else ref


def linked_refs(text):
    """A news ref for every web address the summary gives. News is found on the internet by the model
    itself and written straight into the summary, without a tag for each item; the address is what
    names it."""
    return list(dict.fromkeys("news:" + same_page(url) for url in _addresses(text)))


def told_news(hb, now=None):
    """The addresses (same_page) of the news already sent."""
    return {
        same_page(item["ref"][5:])
        for item in told_entries(hb, now or time.time())
        if item["ref"].startswith("news:")
    }


def without_told_news(text, told):
    """(text, addresses dropped): a summary without the news items the user already got. told is told_news().

    The model is shown what was told and still sends an item again (found in live runs: the task that
    searches does not see that list). An item is a paragraph, or one line of a list; it goes when it
    gives web addresses and every one of them was already sent. A line that ends on a colon and is
    left with nothing under it goes too."""
    if not told or not text:
        return text or "", []
    dropped, blocks = [], []
    for block in re.split(r"\n[ \t]*\n", text):
        lines = block.split("\n")
        listed = sum(1 for line in lines if re.match(r"[ \t]*(?:[-*•]|\d+[.、)])[ \t]", line)) > 0
        parts = lines if listed else [block]
        kept = []
        for part in parts:
            urls = [same_page(url) for url in _addresses(part)]
            if urls and all(url in told for url in urls):
                dropped += urls
            else:
                kept.append(part)
        if len(kept) < len(parts):
            while kept and kept[-1].rstrip().endswith((":", "：")):
                kept.pop()
        if kept:
            blocks.append("\n".join(kept))
    if not dropped:
        return text, []
    return "\n\n".join(blocks).strip(), list(dict.fromkeys(dropped))


def remember_told(agent_id, refs, now=None, text=None):
    """Store the matters of a summary that was sent (tags, named titles, news URLs, and audit misses)."""
    now = now or time.time()
    raw_refs = list(dict.fromkeys(ref for ref in refs or [] if isinstance(ref, str) and ref))
    if not raw_refs and not text:
        return

    def _apply(hb):
        told = {
            news_ref(item["ref"]): {**item, "ref": news_ref(item["ref"])}
            for item in told_entries(hb, now)
        }
        state = dict(hb.get("proactive") or {})
        names = state.get("lead_names") or {}
        links = linked_refs(text) if state.get("links") else []
        merged = list(
            dict.fromkeys(
                [
                    news_ref(r)
                    for r in resolve_refs(raw_refs, state.get("leads") or {})
                    + named_refs(text, names)
                ]
                + links
            )
        )
        audit = state.pop("audit_at", None)
        if not merged and audit is None:
            return False, None
        if audit and now - audit < _AUDIT_OPEN_SEC:
            known = set(told) | set(state.get("leads") or {})
            missed = [ref for ref in merged if ref not in known and not ref.startswith("news:")]
            hb["stats"] = {
                **(hb.get("stats") or {}),
                "audit_new": (hb.get("stats") or {}).get("audit_new", 0) + len(missed),
            }
        for ref in merged:
            told[ref] = _entry(
                told.get(ref), ref, now, (told.get(ref) or {}).get("times", 0) + 1, names.get(ref)
            )
        hb["told"] = _kept(told)
        if state:
            hb["proactive"] = state
        return True, None

    mutate(agent_id, _apply)


def _kept(told):
    """The entries to store, oldest first: the latest _TOLD_MAX matters and the latest _NEWS_MAX news."""
    items = sorted(told.values(), key=lambda item: item["at"])
    news = [item for item in items if item["ref"].startswith("news:")][-_NEWS_MAX:]
    rest = [item for item in items if not item["ref"].startswith("news:")][-_TOLD_MAX:]
    return sorted(rest + news, key=lambda item: item["at"])


def _entry(known, ref, now, times, title=None):
    """One told matter. The title of its lead is kept when there is one: it is how the matter is shown
    when the user asks not to hear of it again (told_list)."""
    title = title or (known or {}).get("title")
    return {"ref": ref, "at": now, "times": times, **({"title": title} if title else {})}


def told_list(config, now=None):
    """The matters told and still kept, newest first: {"ref", "at", "times", "title"?, "dismissed"}.
    For the tool that lets the user say which one not to raise again (dismiss_told)."""
    now = now or time.time()
    return [
        {**item, "dismissed": item.get("times", 1) >= _MAX_TIMES}
        for item in sorted(
            told_entries(settings(config), now), key=lambda item: item["at"], reverse=True
        )
    ]


def dismiss_told(agent_id, refs, now=None):
    """Dismiss matters by storing each as told _MAX_TIMES times; returns the refs dismissed."""
    now = now or time.time()
    if isinstance(refs, str):
        refs = [refs]
    raw_refs = [
        ref.strip().strip("()（）") for ref in refs or [] if isinstance(ref, str) and ref.strip()
    ]
    if not raw_refs:
        return []

    def _apply(hb):
        told = {item["ref"]: dict(item) for item in told_entries(hb, now)}
        state = hb.get("proactive") or {}
        resolved = resolve_refs(raw_refs, {**(state.get("leads") or {}), **told})
        for ref in resolved:
            told[ref] = _entry(
                told.get(ref), ref, now, _MAX_TIMES, (state.get("lead_names") or {}).get(ref)
            )
        if resolved:
            hb["told"] = _kept(told)
        return bool(resolved), resolved

    return mutate(agent_id, _apply, default=[])


def told_block(db, agent, now=None):
    """The matters already told, for the check's turn and for the turn that reports its task."""
    from personal_agent.scheduling.schedules import user_zone, zone

    now = now or time.time()
    hb = settings(agent.config)
    tz, hide = zone(user_zone(agent.config)), hidden_refs(hb, now)
    quiet, again, news = [], [], []
    told = sorted(told_entries(hb, now), key=lambda item: item["at"], reverse=True)
    # News has its own lines: the other matters must not push an address out of what the model is shown.
    for item in [item for item in told if not item["ref"].startswith("news:")][:_TOLD_SHOWN] + [
        item for item in told if item["ref"].startswith("news:")
    ]:
        line = (
            "- "
            + item["ref"]
            + " (told "
            + datetime.fromtimestamp(item["at"], tz).strftime("%m-%d")
            + ")"
        )
        (
            news if item["ref"].startswith("news:") else quiet if item["ref"] in hide else again
        ).append(line)
    lines = ["# Already told", "Do not raise these matters now:", *(quiet or ["(none)"])]
    if news:
        lines += ["News already sent. Never send an item with one of these addresses again:", *news]
    if again:
        lines += [
            "Told more than 3 days ago. Raise one of these again only when it is still open, and say that you raised it before:",
            *again,
        ]
    return "\n".join(lines)
