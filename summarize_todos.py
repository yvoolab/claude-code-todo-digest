#!/usr/bin/env python3
"""Compress a repo's TODO section (e.g. a `## TODO` block in .claude/CLAUDE.md)
into a short summary suitable for a nightly digest email.

Why this exists: real-world TODO lists often keep each `- [ ]` item as a full
paragraph of background/diagnosis/decision context (written for a future
session, human or AI, to pick back up). Pasting that whole thing into an email
verbatim is a wall of text nobody wants to read every night. This script does
two deterministic things (zero LLM calls, zero inference cost, pure regex):

  1. Actionable items (the "real TODO" sections) -> keep only the `**title**`,
     drop everything after the colon.
  2. Non-actionable sections (brainstorm / backlog / reference / watch-list --
     anything matching FOLD_SECTIONS) -> collapse the whole section into one
     line `- ▸ <section name> (see repo)`, so the reader knows it exists
     without having to scroll through it.

Format assumption: items look like `- [ ] **Title**: details`. This is a
convention your repo's TODO-writing guidelines should enforce consistently,
which is what makes a reliable regex extraction possible. Items without bold
fall back to taking the text before the first `:`/`(` or the first 40 chars.

Staleness flagging (blocked items only): only items whose entire bullet block
(title line + any indented sub-lines) contain one of BLOCKED_MARKERS are aged.
An item with no date gets "no date"; a blocked item whose most recent past
date is more than 7 days old gets "stale N days"; an item with only a future
date (a deadline, not a staleness signal) is left unflagged. Rationale: a
digest email is a poor messenger for staleness -- if a "needs a decision from
you" item has been sitting for weeks, the email should surface that fact
itself rather than relying on the reader to notice.

Usage: python3 summarize_todos.py <path-to-markdown-file>
Output: summary lines to stdout (nothing printed if there is no TODO section).

Configuration (env vars, all optional):
  TODO_HEADING     Regex matched against a `## <heading>` line to find the
                    start of the TODO section. Default: 'TODO|Backlog|待办'
  FOLD_SECTIONS    Regex matched against `### <name>` sub-headings inside the
                    TODO section; a match collapses that sub-section (and
                    everything after it, up to the next fold-worthy heading)
                    into a single pointer line. Default:
                    'brainstorm|icebox|someday|reference|watch(list)?'
  BLOCKED_MARKERS  Comma-separated literal substrings that mark an item as
                    "blocked on a human decision" for staleness purposes.
                    Default: '🔥'
"""
import datetime
import os
import re
import sys

BLOCKED_MARKERS = tuple(
    m for m in os.environ.get('BLOCKED_MARKERS', '🔥').split(',') if m
)
TODO_HEADING_RE = re.compile(
    r'^##\s+.*(?:' + os.environ.get('TODO_HEADING', 'TODO|Backlog|待办') + r')',
    re.IGNORECASE,
)
FOLD_SECTIONS_RE = re.compile(
    os.environ.get('FOLD_SECTIONS', r'brainstorm|icebox|someday|reference|watch(list)?'),
    re.IGNORECASE,
)

FULL_DATE_RE = re.compile(r'20\d{2}-\d{2}-\d{2}')
# Bare MM-DD (year-less, e.g. "07-13"): must not be adjacent to another digit,
# so it doesn't accidentally bite into the tail of a full date matched above.
MMDD_RE = re.compile(r'(?<!\d)(\d{2})-(\d{2})(?!\d)')

# Urgency-emoji prefixes worth keeping (everything else is decorative noise
# and gets stripped so the digest stays scannable).
URGENCY = set('🔴🟠🟡🔥🐛🔧🎯📅⏸⏳🚀🧊📊💡❌🚨')


def clean_name(header):
    """'### 3 · Brainstorm · Unscheduled (not urgent)' -> 'Brainstorm · Unscheduled'"""
    h = re.sub(r'^#{2,4}\s*', '', header)
    h = re.sub(r'^\d+\s*·\s*', '', h)        # strip a leading "3 · " ordinal
    h = re.split(r'[（(]', h)[0]              # strip a trailing parenthetical
    return h.strip()


def headline(line):
    """'- [ ] **Title** (note): details' -> '- Title' (keeps a leading urgency emoji)."""
    body = re.sub(r'^- \[ \] ', '', line).strip()
    m = re.match(r'^([\U0001F000-\U0001FAFF☀-➿️\s]+)', body)
    lead = ''.join(c for c in (m.group(1) if m else '') if c in URGENCY)
    b = re.search(r'\*\*(.+?)\*\*', body)
    text = (b.group(1) if b else re.split(r'[：（(:]', body)[0][:40]).strip()
    prefix = (lead + ' ') if (lead and not text.startswith(lead[0])) else ''
    return f'- {prefix}{text}'


def collect_block(lines, i):
    """Collect item line i (a top-level `- [ ] ` bullet) plus any indented
    sub-lines that follow it, forming the item's full block. Stops at the
    first unindented line or blank line -- sub-lines are expected to follow
    the title line immediately with no blank line in between.
    Returns (block text, index of the next line to process)."""
    block = [lines[i]]
    j = i + 1
    n = len(lines)
    while j < n:
        ln = lines[j]
        if ln.strip() == '' or ln == ln.lstrip():
            break
        block.append(ln)
        j += 1
    return '\n'.join(block), j


def is_blocked(block):
    """Does the entire bullet block contain one of BLOCKED_MARKERS?"""
    return any(m in block for m in BLOCKED_MARKERS)


def extract_dates(block, year):
    """Pull every date out of a block: full dates (2026-07-13), or bare
    MM-DD (07-13) completed with `year`."""
    dates = []
    for m in FULL_DATE_RE.finditer(block):
        try:
            dates.append(datetime.date.fromisoformat(m.group()))
        except ValueError:
            pass
    # Mask out already-matched full dates so MM-DD doesn't double-count a bite
    # out of their tail.
    masked = FULL_DATE_RE.sub(lambda m: ' ' * len(m.group()), block)
    for mm, dd in MMDD_RE.findall(masked):
        try:
            dates.append(datetime.date(year, int(mm), int(dd)))
        except ValueError:
            pass
    return dates


def stale_flag(block, today):
    """Staleness suffix for a blocked item: ' no date' / ' stale Nd' / ''.
    Non-blocked items, or items with only a future date (a deadline), are
    never flagged."""
    if not is_blocked(block):
        return ''
    dates = extract_dates(block, today.year)
    if not dates:
        return ' ⚠️no date'
    past = [d for d in dates if d <= today]
    if not past:
        return ''  # only a future date = a deadline, not a staleness signal
    age = (today - max(past)).days
    return f' ⚠️stale {age}d' if age > 7 else ''


def summarize(md_text, today=None):
    today = today or datetime.date.today()
    lines = md_text.split('\n')
    in_sec = collapsed = False
    todos, folded = [], []
    i, n = 0, len(lines)
    while i < n:
        ln = lines[i]
        if TODO_HEADING_RE.match(ln):
            in_sec = True
            i += 1
            continue
        if in_sec and ln.startswith('## '):       # left the TODO section
            break
        if not in_sec:
            i += 1
            continue
        if ln.startswith('### ') and FOLD_SECTIONS_RE.search(ln):
            collapsed = True
            folded.append(clean_name(ln))
            i += 1
            continue
        if collapsed:
            # From the first folded sub-heading on: keep one pointer line per
            # subsequent ### heading, drop everything else.
            if ln.startswith('### '):
                folded.append(clean_name(ln))
            i += 1
            continue
        if ln.startswith('- [ ] '):
            block, next_i = collect_block(lines, i)
            todos.append(headline(ln) + stale_flag(block, today))
            i = next_i
            continue
        i += 1
    out = list(todos)
    out += [f'- ▸ {name} (see repo)' for name in folded]
    return out


def main():
    if len(sys.argv) < 2:
        sys.exit('usage: summarize_todos.py <path-to-markdown-file>')
    with open(sys.argv[1], encoding='utf-8') as f:
        out = summarize(f.read())
    if out:
        sys.stdout.write('\n'.join(out) + '\n')


def _selfcheck():
    """assert-based self-check: run `python3 summarize_todos.py --selfcheck`"""
    today = datetime.date(2026, 7, 21)   # fixed reference date, reproducible
    sample = '\n'.join([
        '## TODO',
        '### 1 · Time-boxed',
        '- [ ] **📅 2026-07-10 · Reddit revival**（stalled）: long diagnosis details… hundreds of words',
        '- [ ] no-bold item: should fall back to text before the colon',
        '### 2 · Active work',
        '- [ ] **C1 customer-service automation (SDK)**: details details',
        '- [ ] 🔥 **no-date blocked item**: needs a decision, no date written',
        '- [ ] 🔥 **old blocked item** (2026-07-01): waiting on a decision',
        '- [ ] 🔥 **new blocked item** (2026-07-18): waiting on a decision',
        '- [ ] 🎯 **future item** (2026-08-11): deadline, not yet due',
        '- [ ] 🔥 **continued blocked item**: waiting on a decision',
        '  - detail: finished on 07-13',
        '- [ ] **old non-blocked item** (2026-01-01): stale info but not blocked, no flag',
        '### 3 · Brainstorm · unscheduled (not urgent)',
        '- [ ] **FR1 idea**: detail',
        '- a plain prose bullet, should not be captured by anything',
        '### 4 · Watchlist · n=1',
        '- [ ] **some observation**: detail',
        '## Next section',
        '- [ ] should not be captured',
    ])
    out = summarize(sample, today=today)
    assert out[0] == '- 📅 2026-07-10 · Reddit revival', out[0]
    assert out[1] == '- no-bold item', out[1]
    assert out[2] == '- C1 customer-service automation (SDK)', out[2]
    # three cases: no date / stale >7d / <=7d or future-only (deadline) unflagged
    assert out[3] == '- 🔥 no-date blocked item ⚠️no date', out[3]
    assert out[4] == '- 🔥 old blocked item ⚠️stale 20d', out[4]
    assert out[5] == '- 🔥 new blocked item', out[5]          # 3 days ago, <=7d unflagged
    assert out[6] == '- 🎯 future item', out[6]               # future-only date = deadline, unflagged
    assert out[7] == '- 🔥 continued blocked item ⚠️stale 8d', out[7]  # date on an indented sub-line still counts (block)
    assert out[8] == '- old non-blocked item', out[8]         # not blocked, old date never flagged
    assert '- ▸ Brainstorm · unscheduled (see repo)' in out, out
    assert '- ▸ Watchlist · n=1 (see repo)' in out, out
    assert not any('FR1' in o for o in out), 'brainstorm details should not appear'
    assert not any('should not be captured' in o for o in out), 'leaked past the TODO section'
    assert not any('some observation' in o for o in out), 'folded-section details should not appear'
    # Counting regression guard: a consuming workflow may count real items with
    # `grep -c '^- '` and subtract folded pointer lines with `^- ▸` to get a
    # pending count. Staleness flags must never make a real item look like a
    # folded line.
    for o in out[:9]:
        assert o.startswith('- ') and not o.startswith('- ▸'), f'counting logic broken: {o}'
    print('selfcheck OK')
    for o in out:
        print(' ', o)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--selfcheck':
        _selfcheck()
    else:
        main()
