#!/usr/bin/env python3
"""
Scrape subject updates from the MIT EECS website.

The subject-updates pages list special-topics subjects (6.S9xx and friends)
that the Fireroad API does not carry until they get a permanent number.
This parses the page for one term and writes the ML-relevant subset to
data/subject_updates_<term>.json in the same shape as course_data.json.
"""
import html
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

# EECS subject-updates pages by semester. The slugs are not uniform, so list them.
SUBJECT_UPDATE_URLS = {
    "fall_2025": "https://www.eecs.mit.edu/academics/subject-updates/subjects-update-fall-2025/",
    "spring_2026": "https://www.eecs.mit.edu/academics/subject-updates/subject-updates-spring-2026/",
    "fall_2026": "https://www.eecs.mit.edu/academics/subject-updates/subject-updates-fall-2026/",
    "spring_2027": "https://www.eecs.mit.edu/academics/subject-updates/subject-updates-spring-2027/",
}

# Term to scrape (a key above, default the latest), and the file suffix it is
# written under: "spring_2027" -> "sp27".
TERM = sys.argv[1] if len(sys.argv) > 1 else list(SUBJECT_UPDATE_URLS)[-1]
TERM_SUFFIX = TERM[:2] + TERM[-2:]

# Words that mark a subject as ML-relevant enough for the tree.
ML_KEYWORDS = [
    "machine learning",
    "machine-learning",
    "deep learning",
    "neural network",
    "reinforcement learning",
    "artificial intelligence",
    "generative ai",
    "language model",
    "llm",
    "ai agents",
    "ai coding",
    "ai-assisted",
    "ai alignment",
    "foundation model",
    "transformer",
    "computer vision",
    "natural language",
    "statistical learning",
    "statistical inference",
    "accelerator",
    "learning agents",
    "learning-theoretic",
    "learning through human feedback",
]

# Subjects that trip the keyword filter but are not ML subjects.
EXCLUDE = {
    "6.S964",  # Electric Energy Markets; mentions ML/AI only in passing
}

# Subjects to keep even if the keyword filter misses them.
INCLUDE = set()


def fetch_subject_updates(url: str) -> str:
    """Fetch HTML content from a subject updates page."""
    print(f"Fetching from {url}...")

    req = urllib.request.Request(url, headers={"User-Agent": "MLCoursesTree/1.0"})

    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.read().decode("utf-8")
    except urllib.error.URLError as e:
        print(f"Error fetching data: {e}")
        return ""


def clean(text: str) -> str:
    """Unescape entities and collapse whitespace."""
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def parse_heading(heading: str) -> tuple:
    """
    Split a subject heading into course numbers and title.

    Headings look like "6.S951 AI for Science: ..." or
    "NEW 6.3930/2  AI and Decision Making in Medicine: ... (was 6.S043/6.S983)".
    A trailing "/N" is shorthand for a sibling number sharing the same stem.
    """
    heading = re.sub(r"^\s*NEW\s+", "", heading)
    # "6.S985 (also under MAS.S60, ...) Modeling: ..." -- drop the cross-listing note.
    heading = re.sub(r"\s*\(also\b[^)]*\)", "", heading)

    match = re.match(r"^(\d+[A-Z]*\.[A-Z]?\d+(?:\s*/\s*(?:\d+[A-Z]*\.)?[A-Z]?\d+)*)\s+(.+)$", heading)
    if not match:
        return [], ""

    numbers_raw, title = match.group(1), match.group(2).strip()
    parts = [p.strip() for p in numbers_raw.split("/")]
    primary = parts[0]
    stem = primary[: primary.rindex(".") + 1]

    numbers = [primary]
    for part in parts[1:]:
        # "6.3930/2" means 6.3932: the suffix replaces the primary's tail.
        if "." in part:
            numbers.append(part)
        else:
            base = primary.split(".", 1)[1]
            numbers.append(stem + base[: len(base) - len(part)] + part)

    return numbers, title


def parse_units(units_raw: str) -> int:
    """Turn "3-0-9", "12 units (3-1.5-7.5)", or "12" into a total unit count."""
    triple = re.search(r"(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)", units_raw)
    if triple:
        return round(sum(float(g) for g in triple.groups()))

    plain = re.search(r"\d+", units_raw)
    return int(plain.group(0)) if plain else 12


def strip_tags(fragment: str) -> str:
    return clean(re.sub(r"<[^>]+>", "", fragment))


def parse_page(page_html: str) -> list:
    """
    Parse a subject updates page into a list of course dicts.

    Two layouts exist. Current terms load an eecsis.mit.edu plugin whose fields
    sit in a table ("<td>Level:</td><td>...</td>"). Older terms have the
    subjects inline as "<li>Level: U</li>" or "<p>Level: Graduate</p>", with
    the description in the paragraphs after a "Description" paragraph.
    """
    courses = []

    # Each subject is a block introduced by a wp-block-separator rule.
    blocks = re.split(r'<hr class="wp-block-separator[^>]*/>', page_html)[1:]

    for block in blocks:
        heading_match = re.search(r"<h6[^>]*>(.*?)</h6>", block, re.DOTALL)
        if not heading_match:
            continue

        heading = re.sub(r"<a [^>]*>\s*§\s*</a>", "", heading_match.group(1))
        numbers, title = parse_heading(strip_tags(heading))
        if not numbers:
            continue

        pairs = re.findall(r"<td>([^<]*?):</td>\s*<td[^>]*>(.*?)</td>", block, re.DOTALL)
        pairs += re.findall(r"<(?:li|p)[^>]*>\s*(Level|Units|Instructors?):\s*(.*?)</(?:li|p)>", block, re.DOTALL)
        fields = {clean(key): strip_tags(value) for key, value in pairs}

        desc_match = re.search(r'<div style="white-space: pre-line;">(.*?)</div>', block, re.DOTALL)
        if desc_match:
            description = clean(desc_match.group(1))
        else:
            after = re.split(r"<p[^>]*>\s*Description\s*</p>", block, maxsplit=1)
            paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", after[1], re.DOTALL) if len(after) == 2 else []
            description = " ".join(strip_tags(p) for p in paragraphs)

        # "Undergraduate and Graduate" subjects are listed as U, matching Fireroad.
        level = "U" if fields.get("Level", "").startswith("U") else "G"

        courses.append({
            "course_numbers": numbers,
            "title": title,
            "description": description,
            "instructors": fields.get("Instructors") or fields.get("Instructor", ""),
            "level": level,
            "units": parse_units(fields.get("Units", "")),
        })

    return courses


def is_ml_relevant(course: dict) -> bool:
    """Keep subjects whose title or description reads as machine learning."""
    if any(num in EXCLUDE for num in course["course_numbers"]):
        return False
    if any(num in INCLUDE for num in course["course_numbers"]):
        return True

    text = (course["title"] + " " + course["description"]).lower()
    return any(keyword in text for keyword in ML_KEYWORDS)


def clean_instructors(raw: str) -> str:
    """Drop the department parentheticals and normalize separators."""
    # A parenthetical marks the end of a name, so turn it into a separator.
    names = re.split(r"\s*(?:[,;]|\band\b)\s*", re.sub(r"\s*\([^)]*\)", ";", raw))
    return ", ".join(name.strip() for name in names if name.strip())


def build_course_data(courses: list, term: str) -> dict:
    """Convert a course list to the lookup dict the build script expects."""
    result = {}

    for course in courses:
        description = course["description"]
        if len(description) > 300:
            description = description[:300] + "..."

        course_data = {
            "level": course["level"],
            "offered_fall": term.startswith("fall"),
            "offered_spring": term.startswith("spring"),
            "offered_IAP": False,
            "offered_summer": False,
            "title": course["title"],
            "description": description,
            "catalog_url": f"http://student.mit.edu/catalog/search.cgi?search={course['course_numbers'][0]}",
            "course_url": "",
            "units": course["units"],
            "instructors": clean_instructors(course["instructors"]),
        }

        for num in course["course_numbers"]:
            result[num] = course_data

    return result


def main():
    print("=" * 60)
    print("MLCoursesTree - Subject Updates Scraper")
    print("=" * 60)

    page_html = fetch_subject_updates(SUBJECT_UPDATE_URLS[TERM])

    # Current terms load their subject list from an eecsis.mit.edu plugin.
    plugin = re.search(r"https://eecsis\.mit\.edu/plugins/subj_\w+\.html", page_html)
    if plugin:
        page_html = fetch_subject_updates(plugin.group(0))
    if not page_html:
        print("No HTML fetched; leaving existing data in place.")
        return

    all_courses = parse_page(page_html)
    courses = [c for c in all_courses if is_ml_relevant(c)]

    print(f"Parsed {len(all_courses)} subjects, kept {len(courses)} as ML-relevant")
    for course in courses:
        print(f"  {'/'.join(course['course_numbers']):22s} {course['title']}")

    skipped = [c for c in all_courses if c not in courses]
    if skipped:
        print("\nSkipped:")
        for course in skipped:
            print(f"  {'/'.join(course['course_numbers']):22s} {course['title']}")

    course_data = build_course_data(courses, TERM)

    output_path = Path(__file__).parent.parent / "data" / f"subject_updates_{TERM_SUFFIX}.json"
    output_path.parent.mkdir(exist_ok=True)

    with open(output_path, "w") as f:
        json.dump(course_data, f, indent=2, sort_keys=True)

    print(f"\nWritten to {output_path}")

    undergrad = sum(1 for c in courses if c["level"] == "U")
    grad = sum(1 for c in courses if c["level"] == "G")

    print(f"\nSummary:")
    print(f"  Total courses: {len(courses)}")
    print(f"  Undergrad (U): {undergrad}")
    print(f"  Graduate (G):  {grad}")
    print(f"  Total entries: {len(course_data)} (including cross-listings)")


if __name__ == "__main__":
    main()
