"""Remembers where you've applied and which job sites you have an account on.

Both lists are kept in the private folder as spreadsheets you can open yourself:
  applications.csv - one line for every application that was submitted
  accounts.csv     - one line for every job site you have an account on
"""
import csv
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

PRIVATE = Path(__file__).resolve().parent / "private"  # the agent can't open this folder
APPLICATIONS = PRIVATE / "applications.csv"
ACCOUNTS = PRIVATE / "accounts.csv"
APPLICATION_COLUMNS = ["Date", "Company", "Job title", "Link"]
ACCOUNT_COLUMNS = ["Date", "Company", "Site", "Email"]

# Endings that don't change which company it is: "Acme Inc." is "Acme".
COMPANY_ENDINGS = {
    "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
    "plc", "lp", "llp", "ulc", "gmbh",
}


def read(path):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as file:
        return [{k: v or "" for k, v in row.items() if k} for row in csv.DictReader(file)]


def add(path, columns, values):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    new = not path.is_file() or path.stat().st_size == 0
    # Names come from web pages, so keep them on one line and never let a spreadsheet run them.
    values = [" ".join(str(value).split()) for value in values]
    values = ["'" + value if value[:1] in ("=", "+", "-", "@") else value for value in values]
    cut_off = not new and not path.read_bytes().endswith(b"\n")  # some editors drop the last line end
    with path.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as file:
        writer = csv.writer(file)
        if cut_off:
            file.write("\r\n")
        if new:
            writer.writerow(columns)
        writer.writerow(values)
    path.chmod(0o600)


def host(link):
    """The site part of a link: "https://Jobs.Acme.com/apply" gives "jobs.acme.com"."""
    link = link.strip()
    try:
        name = urlsplit(link if "://" in link else f"https://{link}").hostname or ""
    except ValueError:
        return ""
    return name.removeprefix("www.")


def company_words(name):
    words = re.findall(r"\w+", name.lower().replace("'", "").replace("’", "").replace(".", ""))
    if words[:1] == ["the"]:
        words = words[1:]
    while len(words) > 1 and words[-1] in COMPANY_ENDINGS:
        words.pop()
    return words


def same_company(one, other):
    """True for the same name, or one that starts with the other, like Acme and Acme Canada."""
    one, other = company_words(one), company_words(other)
    shortest = min(len(one), len(other))
    return shortest > 0 and one[:shortest] == other[:shortest]


def save_application(company, title, link):
    add(APPLICATIONS, APPLICATION_COLUMNS, [f"{datetime.now():%Y-%m-%d}", company, title, link])


def save_account(company, site, email):
    """Remember an account. Returns False if it was already on the list."""
    site = host(site)
    if not site:
        raise ValueError("That isn't a web address")
    for row in read(ACCOUNTS):
        if row.get("Site") == site and same_company(row.get("Company", ""), company):
            return False
    add(ACCOUNTS, ACCOUNT_COLUMNS, [f"{datetime.now():%Y-%m-%d}", company, site, email])
    return True


def applied_links():
    """Every link you've applied to, with the date."""
    return {row["Link"]: row.get("Date", "") for row in read(APPLICATIONS) if row.get("Link")}


def look_up(company, site):
    """Return your past applications to this company, and accounts there or on this site."""
    site = host(site)
    applications = [r for r in read(APPLICATIONS) if same_company(r.get("Company", ""), company)]
    accounts = [
        r for r in read(ACCOUNTS)
        if same_company(r.get("Company", ""), company) or (site and r.get("Site") == site)
    ]
    return applications, accounts
