"""Control the job agent from your phone, through your own private Telegram bot.

First time:  python phone.py --setup
After that:  python phone.py          (leave it running)
             python phone.py --auto   (submits without asking you first)

Text the bot a job link and it applies. It offers to write a cover letter first.
When it needs you, it texts you back.
"""
import argparse
import asyncio
import getpass
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import agent
import history

# ---------------------------------------------------------------- settings
ANSWER_WAIT = 50 * 60  # seconds to wait for your reply before giving up on a job

API = "https://api.telegram.org"
SETTINGS = agent.PRIVATE / "telegram.json"  # the agent can't open this folder
APPLIED = agent.PRIVATE / "applied.txt"     # links you've already applied to
ON_MAC = sys.platform == "darwin"           # only a Mac can read your text messages
# On a server, start.sh sets these so you can open the agent's browser from your phone.
SCREEN_URL = os.environ.pop("SCREEN_URL", "").strip().rstrip("/")
SCREEN_PASSWORD = os.environ.pop("SCREEN_PASSWORD", "")
SUBMIT = object()  # what a tap on Submit returns; typed text can never equal it
LINK = re.compile(r"https?://[^\s<>\"]+")

HELP = (
    "Send me a job link and I'll apply. Send several and I'll do them one at a time.\n"
    "I'll ask if you want a cover letter before I start each one.\n\n"
    "/status - what I'm working on\n"
    "/stop - stop the current application\n"
    "/help - show this"
)

PHONE_RULES = """
Phone
- The applicant is away from the computer and replies by text message. Keep questions short and \
plain, and put related questions in one message. Ask them to reply "ok" instead of pressing Enter.
- Before asking about something on the page, such as a CAPTCHA, an error or a confusing field, take \
a screenshot. The newest screenshot is sent along with your question automatically.
- Take a full-page screenshot right before calling confirm_submit, so they can see the form.
- If a site texts a code and you don't have get_text_code, call ask_user straight away and ask the \
applicant to send you the code.
"""


def screen_link():
    """A link that opens the agent's browser, or nothing when there isn't one."""
    if not SCREEN_URL:
        return ""
    # Everything after # stays in your browser and is never sent to a server.
    return f"{SCREEN_URL}/vnc.html#autoconnect=1&resize=scale&password={SCREEN_PASSWORD}"


# ---------------------------------------------------------------- Telegram
class TelegramError(Exception):
    def __init__(self, text, code=0, retry_after=0):
        super().__init__(text)
        self.code = code
        self.retry_after = retry_after


def telegram(token, method, wait=20, file=None, **values):
    """Call Telegram once. file is an optional (field name, path) to upload."""
    if file:
        field, path = file
        edge = secrets.token_hex(16)
        parts = [
            f'--{edge}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            for name, value in values.items()
        ]
        parts.append(
            f'--{edge}\r\nContent-Disposition: form-data; name="{field}"; '
            f'filename="screenshot{path.suffix}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode()
            + path.read_bytes() + f"\r\n--{edge}--\r\n".encode()
        )
        body, kind = b"".join(parts), f"multipart/form-data; boundary={edge}"
    else:
        body, kind = json.dumps(values).encode(), "application/json"
    request = urllib.request.Request(
        f"{API}/bot{token}/{method}", data=body, headers={"Content-Type": kind}
    )
    try:
        with urllib.request.urlopen(request, timeout=wait) as response:
            return json.load(response)["result"]
    except urllib.error.HTTPError as error:
        try:
            details = json.load(error)
        except ValueError:
            details = {}
        raise TelegramError(
            details.get("description") or f"HTTP {error.code}",
            error.code,
            (details.get("parameters") or {}).get("retry_after", 0),
        ) from None
    except (OSError, ValueError) as error:  # no internet, timed out, or a garbled reply
        raise TelegramError(f"Can't reach Telegram ({type(error).__name__})") from None


def buttons(*choices):
    return {"inline_keyboard": [[{"text": text, "callback_data": data} for text, data in choices]]}


class Bot:
    def __init__(self, token, owner, auto):
        self.token, self.owner, self.auto = token, owner, auto
        self.choosing = {}        # links waiting for your cover letter choice, by button number
        self.points = {}          # your cover letter bullet points, by link
        self.waiting = []         # links still to do
        self.current = None       # link being worked on
        self.task = None
        self.question = None      # the question waiting for your answer
        self.held = None          # a link sent while a question was open
        self.approved = False     # you tapped Submit for the current job
        self.stopped = False
        self.last_photo = 0.0
        self.scripts_ok = {}
        self.sending = asyncio.Lock()
        self.wake = asyncio.Event()
        self.updates = asyncio.Queue()

    # ------------------------------------------------------ sending
    async def call(self, method, tries=5, **values):
        for attempt in range(1, tries + 1):
            try:
                return await asyncio.to_thread(telegram, self.token, method, **values)
            except TelegramError as error:
                temporary = error.code in (0, 429) or error.code >= 500
                if not temporary or attempt == tries:
                    raise
                await asyncio.sleep(max(error.retry_after, 2 * attempt))

    async def send(self, text, choices=None):
        """Text you. Long messages are split; buttons go on the last part."""
        text = text.strip() or "(empty)"
        parts = [text[i:i + 4000] for i in range(0, len(text), 4000)]
        async with self.sending:
            for number, part in enumerate(parts, 1):
                extra = {"reply_markup": choices} if choices and number == len(parts) else {}
                message = await self.call(
                    "sendMessage", chat_id=self.owner, text=part,
                    link_preview_options={"is_disabled": True}, **extra,
                )
        return message["message_id"]

    async def tell(self, text):
        """Send something that isn't worth stopping the job over if it fails."""
        try:
            await self.send(text)
        except TelegramError as error:
            print(f"Couldn't text you: {error}")

    async def send_screenshot(self):
        """Send the agent's newest screenshot, if it's recent and you haven't had it yet."""
        newest = None
        for path in agent.WORKSPACE.rglob("*"):
            if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and path.is_file():
                taken = path.stat().st_mtime
                if taken > max(self.last_photo, time.time() - 180):
                    self.last_photo, newest = taken, path
        if newest is None:
            return
        # Telegram refuses very long pictures as photos, so those go as files.
        for method, field in (("sendPhoto", "photo"), ("sendDocument", "document")):
            try:
                async with self.sending:
                    await self.call(method, tries=2, wait=60, chat_id=self.owner, file=(field, newest))
                return
            except TelegramError as error:
                print(f"Couldn't send the screenshot with {method}: {error}")

    # ------------------------------------------------------ asking you
    async def ask(self, text, submitting=False):
        """Text you a question and wait. The browser stays locked until you answer."""
        agent.open_questions += 1
        try:
            await self.send_screenshot()
            number = secrets.token_hex(4)
            choices = buttons(("Submit", f"submit:{number}"), ("Don't apply", f"skip:{number}"))
            if screen_link():
                text += f"\n\nOpen the browser: {screen_link()}"
            message = await self.send(text, choices if submitting else None)
            self.question = {
                "number": number, "message": message, "submitting": submitting,
                "answer": asyncio.get_running_loop().create_future(),
            }
            return await asyncio.wait_for(self.question["answer"], ANSWER_WAIT)
        except TelegramError as error:
            print(f"Couldn't text you: {error}")
            raise EOFError from None
        except asyncio.TimeoutError:
            await self.tell("I didn't hear back in time, so I won't submit this one.")
            raise EOFError from None
        finally:
            self.question = None
            agent.open_questions -= 1

    def answer(self, text):
        if self.question and not self.question["answer"].done():
            self.question["answer"].set_result(text)

    # ------------------------------------------------------ hearing from you
    def listen(self, loop):
        """Runs in its own thread: wait for your texts and hand them over."""
        offset = 0
        while True:
            try:
                for update in telegram(
                    self.token, "getUpdates", wait=65, timeout=50, offset=offset,
                    allowed_updates=["message", "callback_query"],
                ):
                    offset = update["update_id"] + 1
                    loop.call_soon_threadsafe(self.updates.put_nowait, update)
            except TelegramError as error:
                if error.code in (401, 404):
                    loop.call_soon_threadsafe(self.updates.put_nowait, None)
                    return
                if error.code == 409:
                    print("Another copy of phone.py is running. Close one of them.")
                time.sleep(max(error.retry_after, 5))
            except RuntimeError:  # the program is closing
                return

    async def handle(self, update):
        tap = update.get("callback_query")
        if tap:
            if tap["from"]["id"] == self.owner:
                await self.handle_tap(tap)
            return
        message = update.get("message") or {}
        # Only you, and only in your private chat. Everyone else is ignored.
        if (message.get("from") or {}).get("id") != self.owner or message["chat"]["type"] != "private":
            return
        text = (message.get("text") or message.get("caption") or "").strip()
        reply_to = (message.get("reply_to_message") or {}).get("message_id")
        await self.handle_text(text, message["message_id"], reply_to)

    async def handle_text(self, text, message_id, reply_to=None):
        command = text.lower().split("@")[0]
        if command in ("/stop", "stop"):
            await self.stop()
        elif command == "/status":
            await self.send(self.status())
        elif command.startswith("/"):
            await self.send(HELP)
        elif not text:
            await self.send("I can only read text. Send me a job link or type your answer.")
        elif command.startswith("again ") and LINK.search(text):
            await self.add_links(text, again=True)
        elif letter := self.letter_for(text, reply_to):
            choices = []
            if reply_to != self.choosing[letter]["prompt"]:  # a direct reply is always the points
                if self.question and message_id > self.question["message"]:
                    choices.append(("My answer", "answer"))
                if LINK.search(text):
                    choices.append(("Another job", "job"))
            if choices:
                self.held = {
                    "number": secrets.token_hex(4), "text": text, "letter": letter,
                    "question": self.question and self.question["number"],
                }
                await self.send("Is that for your cover letter, or something else?", buttons(*(
                    (label, f"{action}:{self.held['number']}")
                    for label, action in [("Cover letter", "points"), *choices]
                )))
            else:
                await self.take_points(letter, text)
        elif self.question and message_id > self.question["message"]:
            if LINK.search(text):
                # Could be an answer (your portfolio) or another job, so check.
                self.held = {"number": secrets.token_hex(4), "text": text, "question": self.question["number"]}
                await self.send("Is that your answer, or another job?", buttons(
                    ("My answer", f"answer:{self.held['number']}"),
                    ("Another job", f"job:{self.held['number']}"),
                ))
            elif self.question["submitting"] and command.strip(".! ") in ("y", "yes", "ok", "okay", "submit"):
                await self.send("To submit, tap the Submit button on the summary above.")
            else:
                self.answer(text)
                await self.send("Got it.")
        elif LINK.search(text):
            await self.add_links(text)
        elif self.current:
            await self.send("I'm still working. I'll text you when I need something.\n\n" + self.status())
        else:
            await self.send(HELP)

    async def handle_tap(self, tap):
        action, _, number = (tap.get("data") or "").partition(":")
        question, held, note = self.question, self.held, ""
        if question and question["submitting"] and number == question["number"] and action in ("submit", "skip"):
            if action == "submit":
                self.approved = True
                self.answer(SUBMIT)
                note = "Submitting"
            else:
                await self.stop()
        elif held and number == held["number"] and action in ("answer", "job"):
            self.held = None
            if action == "job":
                await self.add_links(held["text"])
            elif question and question["number"] == held["question"]:
                self.answer(held["text"])
                note = "Got it"
            else:
                note = "That question has closed"
        elif held and number == held["number"] and action == "points":
            self.held = None
            if held["letter"] in self.choosing:
                await self.take_points(held["letter"], held["text"])
        elif number in self.choosing and action == "letter":
            job = self.choosing[number]
            job["prompt"] = await self.send(
                f"Send me your bullet points for the cover letter, all in one message:\n{job['url']}\n\n"
                "Changed your mind? Send skip to go without one."
            )
        elif number in self.choosing and action == "noletter":
            await self.start_job(self.choosing.pop(number)["url"])
        else:
            note = "That button has expired"
        try:
            await self.call("answerCallbackQuery", tries=2, callback_query_id=tap["id"], text=note)
            if tap.get("message"):
                await self.call(
                    "editMessageReplyMarkup", tries=2, chat_id=self.owner,
                    message_id=tap["message"]["message_id"],
                )
        except TelegramError:
            pass  # only tidying up

    # ------------------------------------------------------ jobs
    async def add_links(self, text, again=False):
        done = {}
        if APPLIED.is_file():
            for line in APPLIED.read_text(encoding="utf-8").splitlines():
                date, _, url = line.partition("\t")
                done[url] = date
        done.update(history.applied_links())  # also has the ones you sent from the computer
        for url in dict.fromkeys(link.rstrip(".,;:!?)]}'") for link in LINK.findall(text)):
            if url == self.current or url in self.waiting:
                await self.send(f"That one's already on my list:\n{url}")
            elif url in done and not again:
                await self.send(f"You applied to that one on {done[url]}. To apply again, send:\nagain {url}")
            else:
                await self.offer_letter(url)

    async def offer_letter(self, url):
        """Ask whether to write a cover letter. The job starts once you've chosen."""
        for number in [n for n, job in self.choosing.items() if job["url"] == url]:
            del self.choosing[number]  # you sent the link again, so only the new buttons count
        number = secrets.token_hex(4)
        self.choosing[number] = {"url": url, "prompt": None}
        await self.send(f"Want a cover letter with this one?\n{url}", buttons(
            ("Write one", f"letter:{number}"), ("No cover letter", f"noletter:{number}"),
        ))

    def letter_for(self, text, reply_to):
        """Which cover letter this text has the points for, if any."""
        asked = {job["prompt"]: number for number, job in self.choosing.items() if job["prompt"]}
        if reply_to in asked:
            return asked[reply_to]
        if not asked or (self.question and reply_to == self.question["message"]):
            return None
        if not LINK.sub("", text).strip():
            return None  # nothing but links, so it's another job
        return asked[max(asked)]  # the one asked about last

    async def take_points(self, number, text):
        url = self.choosing.pop(number)["url"]
        if text.lower().strip(".! ") == "skip":
            await self.start_job(url)
        else:
            self.points[url] = text
            await self.start_job(url, "Got your points. ")

    async def start_job(self, url, note="Got it. "):
        self.waiting.append(url)
        self.wake.set()
        ahead = len(self.waiting) - 1 + bool(self.current)
        await self.send(note + (f"{ahead} ahead of it." if ahead else "Starting now.") + f"\n{url}")

    def status(self):
        undecided = [
            "Waiting for your cover letter " + ("points" if job["prompt"] else "choice") + f":\n{job['url']}"
            for job in self.choosing.values()
        ]
        if not self.current:
            return "\n\n".join(["Nothing running."] + undecided if undecided else ["Nothing running. Send me a job link."])
        lines = [f"Working on:\n{self.current}"]
        if self.question:
            lines.append("I'm waiting for your answer to my last question.")
        if screen_link():
            lines.append(f"Watch: {screen_link()}")
        if self.waiting:
            lines.append("Up next:\n" + "\n".join(self.waiting))
        lines += undecided
        return "\n\n".join(lines)

    async def stop(self):
        if self.task and not self.task.done():
            self.stopped = True
            self.task.cancel()
        else:
            await self.send("Nothing is running.")

    async def check_script(self, filename, what):
        """Try one of your scripts, and text you if Microsoft wants you to sign in again."""
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(agent.SCRIPTS / filename), "1", "--json",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            async for line in process.stderr:
                line = line.decode(errors="replace").strip()
                print(f"  {line}")
                if "enter the code" in line:
                    await self.tell(f"Outlook needs you to sign in again. {line}")
            await process.wait()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode != 0:
            await self.tell(f"I can't read your {what}, so I'll ask you for those codes instead.")
        return process.returncode == 0

    async def run_one(self, url):
        """Apply for one job, delete what was made along the way, and return the message to text you."""
        try:
            return await self.apply_to(url)
        finally:
            agent.clean_up()  # after the confirmation screenshot has been sent to you

    async def apply_to(self, url):
        agent.STARTED = datetime.now()
        agent.outcome.clear()
        points = self.points.pop(url, None)
        self.last_photo = time.time()
        problem = "the agent stopped before finishing"
        try:
            agent.check_files()
            self.scripts_ok["latest_outlook.py"] = await self.check_script("latest_outlook.py", "Outlook email")
            if ON_MAC:
                self.scripts_ok["latest_messages.py"] = await self.check_script("latest_messages.py", "text messages")
            await agent.apply(url, self.auto, points)
        except SystemExit as error:  # how agent.py reports a setup problem
            problem = str(error)
        except Exception as error:
            problem = f"something went wrong ({type(error).__name__}: {error})"
        details = agent.outcome.get("details")
        if agent.outcome.get("submitted"):
            with APPLIED.open("a", encoding="utf-8") as file:
                file.write(f"{datetime.now():%Y-%m-%d}\t{url}\n")
            await self.send_screenshot()
            return f"Done. {details}"
        check = "\n\nYou had tapped Submit, so check whether it went through." if self.approved else ""
        return f"Not done: {details or problem}{check}\n\n{url}"

    async def work(self):
        while True:
            while not self.waiting:
                self.wake.clear()
                await self.wake.wait()
            self.current = self.waiting.pop(0)
            self.approved = self.stopped = False
            self.task = asyncio.create_task(self.run_one(self.current))
            try:
                await asyncio.wait({self.task})
            finally:
                if not self.task.done():  # the program is closing
                    self.task.cancel()
                    await asyncio.wait({self.task})
            if self.task.cancelled():
                result = "Stopped."
                if self.approved:
                    result += " You had already tapped Submit, so check whether it went through."
            else:
                result = self.task.result()
            self.current = self.held = None
            if self.waiting:
                result += f"\n\nStarting the next one:\n{self.waiting[0]}"
            await self.tell(result)

    async def run(self):
        old = agent.HERE / "applied.txt"  # where earlier versions kept it
        if old.is_file() and not APPLIED.exists():
            old.rename(APPLIED)
        me = await self.call("getMe")
        await self.call("setMyCommands", commands=[
            {"command": "status", "description": "What I'm working on"},
            {"command": "stop", "description": "Stop the current application"},
            {"command": "help", "description": "How to use me"},
        ])
        connect(self)
        threading.Thread(target=self.listen, args=(asyncio.get_running_loop(),), daemon=True).start()
        worker = asyncio.create_task(self.work())
        await self.send("I'm on. Send me a job link.")
        print(f"Running. Text job links to @{me['username']}. Press Ctrl+C here to turn it off.")
        try:
            while True:
                update = await self.updates.get()
                if update is None:
                    sys.exit("Telegram rejected the bot token. Run: python phone.py --setup")
                try:
                    await self.handle(update)
                except TelegramError as error:
                    print(f"Couldn't reply: {error}")
        finally:
            worker.cancel()
            await asyncio.wait({worker})
            unstarted = self.waiting + [job["url"] for job in self.choosing.values()]
            left = " I hadn't started:\n" + "\n".join(unstarted) if unstarted else ""
            try:
                telegram(self.token, "sendMessage", wait=5, chat_id=self.owner, text=f"I'm off.{left}")
            except TelegramError:
                pass


# ------------------------------------------------- hooking into agent.py
def connect(bot):
    """Point agent.py's questions at your phone instead of the terminal."""

    @agent.tool(
        "confirm_submit",
        "Text the applicant a summary of the completed application and get their OK. Call this "
        "right before the final submit button. List every answer you entered and the attached files.",
        {"summary": str},
    )
    async def confirm_submit(args):
        try:
            answer = await bot.ask(
                f"Ready to submit:\n\n{args['summary']}\n\n"
                "Tap Submit, or tell me what to change.", submitting=True,
            )
        except EOFError:
            return agent.reply("The applicant isn't available, so don't submit.", error=True)
        if answer is SUBMIT:
            return agent.reply("Approved. Submit it now.")
        return agent.reply(f"Not approved. Don't submit. The applicant said: {answer}")

    agent.ask_in_terminal = bot.ask
    agent.confirm_submit = confirm_submit
    agent.check_script = lambda filename, what: bot.scripts_ok.get(filename, False)
    agent.INSTRUCTIONS += PHONE_RULES


# ------------------------------------------------------------------- setup
def setup():
    print(
        "1. In Telegram, open a chat with @BotFather (it has a blue check mark).\n"
        "2. Send it /newbot, then pick a name and a username.\n"
        "3. It replies with a token. Paste it below. Treat it like a password.\n"
    )
    token = getpass.getpass("Token (it won't show as you paste): ").strip()
    if not re.fullmatch(r"\d+:[\w-]{30,}", token):
        sys.exit("That doesn't look like a bot token. Copy the whole thing and try again.")
    try:
        me = telegram(token, "getMe")
        code = secrets.token_hex(4)
        print(f"\nOn your phone, open @{me['username']} in Telegram, press Start, and send this code:\n\n  {code}\n")
        offset, owner = 0, None
        while owner is None:
            for update in telegram(token, "getUpdates", wait=65, timeout=50, offset=offset):
                offset = update["update_id"] + 1
                message = update.get("message") or {}
                if (message.get("text") or "").strip().lower() == code and message["chat"]["type"] == "private":
                    owner = message["from"]["id"]
        telegram(token, "getUpdates", offset=offset)  # mark the code as read
        agent.PRIVATE.mkdir(mode=0o700, exist_ok=True)
        SETTINGS.unlink(missing_ok=True)
        with os.fdopen(os.open(SETTINGS, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            json.dump({"token": token, "owner": owner}, file)
        telegram(token, "sendMessage", chat_id=owner, text="Connected. I'll only listen to you.")
    except TelegramError as error:
        sys.exit(f"Setup didn't finish: {error}")
    print("Connected. Now run: python phone.py")


def main():
    parser = argparse.ArgumentParser(description="Control the job agent from Telegram.")
    parser.add_argument("--setup", action="store_true", help="connect your bot and your phone")
    parser.add_argument("--auto", action="store_true", help="submit without asking you first")
    args = parser.parse_args()
    try:
        if args.setup:
            return setup()
        try:
            settings = json.loads(SETTINGS.read_text())
        except (OSError, ValueError):
            sys.exit("Connect your phone first: python phone.py --setup")
        if ON_MAC:  # keep the Mac awake while this runs
            subprocess.Popen(["caffeinate", "-is", "-w", str(os.getpid())])

        async def start():
            await Bot(settings["token"], settings["owner"], args.auto).run()

        asyncio.run(start())
    except TelegramError as error:
        if error.code in (401, 404):
            sys.exit("Telegram rejected the bot token. Run: python phone.py --setup")
        sys.exit(f"Telegram problem: {error}")
    except KeyboardInterrupt:
        print("\nTurned off.")


if __name__ == "__main__":
    main()
