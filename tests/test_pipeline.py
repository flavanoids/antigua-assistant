#!/usr/bin/env python3
"""End-to-end run of antigua_core.pipeline with a stubbed Backend.

No services needed: STT, LLM and TTS are fakes. This is the parity net for
Phase 2 — the same pipeline the primary and fallback servers run, exercised
through the dispatch table.

Run: python3 tests/test_pipeline.py   (also works under pytest)
"""

import datetime as dt
import importlib
import json
import sys
import tempfile
from pathlib import Path

import _isolated  # noqa: F401  — temp data dir; must precede antigua_core

sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core import jokes, pipeline, settings, turn
from antigua_core.stores import ListStore, MemoryStore, TimerManager

timers_skill = importlib.import_module("antigua_core.skills.timers")
conversation_state = importlib.import_module("antigua_core.conversation_state")
stt = importlib.import_module("antigua_core.stt")


class _FakeSearx:
    def search(self, query, **kw):
        return None, []

    def search_best(self, query, **kw):
        return None, [], query

    def format_for_prompt(self, *a, **kw):
        return ""


def make_backend(transcript, llm_sentences=("Okay.",), identify_speaker=None):
    tmp = Path(tempfile.mkdtemp(prefix="antigua_test_"))

    def transcribe(path):
        return {"text": transcript, "time_s": 0.0, "confidence": 1.0}

    def synthesize(text, lang="en"):
        p = tmp / "out.wav"
        p.write_bytes(b"RIFF")
        return str(p)

    def ask_llm_stream(*a, **kw):
        yield from llm_sentences

    return turn.Backend(
        transcribe=transcribe,
        synthesize=synthesize,
        ask_llm_stream=ask_llm_stream,
        audio_url_base=lambda: "http://test:0",
        memory_store=MemoryStore(path=tmp / "memories.json"),
        list_store=ListStore(path=tmp / "lists.json"),
        timers=TimerManager(),
        weather_cache=None,   # weather route not exercised here
        news_cache=None,
        searxng=_FakeSearx(),
        identify_speaker=identify_speaker,
    )


def run(transcript, **kw):
    pipeline.init(make_backend(transcript))
    return pipeline.run_pipeline("/nonexistent.wav", **kw)


HOUSEHOLD = [{"name": "Alex"}, {"name": "Katherine", "nicknames": ["kat"]}]


def main():
    settings.configure({"household": HOUSEHOLD})
    settings.SEARCH_ENABLED = False

    # Volume with no TV or music backend: never falls back to Antigua's own
    r = run("turn it up")
    assert r["response"] == "I can't control the TV right now." and not r.get("action"), r

    # One-word garbage exemption end-to-end (routes to volume, not garbage)
    r = run("louder")
    assert r["response"] == "I can't control the TV right now.", r

    # Long fixed replies go out a chunk at a time, first audio fast; short
    # ones stay one WAV in the response.
    long_reply = ("Step 1 of 3. In a lidded jar, combine the almond milk, chia seeds, "
                  "maple syrup, and vanilla. Stir well and let it sit five minutes. "
                  "Stir again so the seeds don't clump. Cover and chill overnight.")
    chunks = turn.speech_chunks(long_reply)
    assert len(chunks) == 2 and " ".join(chunks) == long_reply, chunks
    assert 40 <= len(chunks[0]) < 120, chunks
    assert turn.speech_chunks("That's 48.") == ["That's 48."]
    pipeline.init(make_backend(""))
    sent = []
    real_publish = settings.mqtt_publish
    settings.mqtt_publish = lambda topic, payload: sent.append(topic)
    try:
        r = turn.speak(turn.Turn(long_reply, "c", 0), long_reply)
        assert r["streaming"] and r["audio_file"] is None and sent == ["antigua/play"] * 2, (r, sent)
        sent.clear()
        r = turn.speak(turn.Turn("x", "c", 0), "That's 48.")
        assert r["audio_file"] and not r.get("streaming") and not sent, (r, sent)
        r = turn.speak(turn.Turn("x", "c", 0, quiet=True), long_reply)
        assert r["audio_file"] and not sent, (r, sent)   # dry runs keep one WAV
    finally:
        settings.mqtt_publish = real_publish

    # Send to phone (LocalSend): lists and the open recipe; delivery faked
    from antigua_core import localsend, recipe_session
    from antigua_core.recipe import Recipe
    from antigua_core.recipe_session import CookSession
    sent_cards = []
    real_deliver = localsend.deliver
    localsend.deliver = lambda build, what, client=None: (sent_cards.extend(build()), True)[1]
    settings.LOCALSEND_TARGET_IP = "192.168.1.100"
    try:
        be = make_backend("send my grocery list to my phone")
        be.list_store.add("shopping", ["milk", "eggs"])
        pipeline.init(be)
        r = pipeline.run_pipeline("/nonexistent.wav")
        assert r["response"] == "I'm sending your shopping list to your phone.", r
        assert sent_cards[-1].filename == "shopping_list.html" and b"eggs" in sent_cards[-1].content, sent_cards
        r = run("send my to-do list to my phone")
        assert r["response"] == "Your to-do list is empty.", r
        r = run("send this recipe to my phone")
        assert r["response"] == "There's no recipe open right now.", r
        recipe_session.save(CookSession("pancakes", [Recipe(
            "Fluffy Pancakes", "Example Kitchen", "https://example.com/p",
            ["2 cups flour", "1 cup milk"], steps=["Whisk.", "Cook."], servings="serves 4")]))
        r = run("send the ingredients list to my phone")
        assert r["response"].startswith("I'm sending the ingredients for") and r["response"].endswith("to your phone."), r
        assert b"2 cups flour" in sent_cards[-1].content and b"Whisk." not in sent_cards[-1].content
        r = run("send this to my phone")   # cooking is newer than any trip
        assert r["response"].endswith("recipe to your phone."), r
        assert b"Whisk." in sent_cards[-1].content, sent_cards[-1].content
        localsend.deliver = lambda build, what, client=None: False
        r = run("send this recipe to my phone")
        assert r["response"] == localsend.UNREACHABLE, r
        settings.LOCALSEND_TARGET_IP = ""
        r = run("send this recipe to my phone")
        assert r["response"] == localsend.NOT_SET_UP, r
    finally:
        localsend.deliver = real_deliver
        settings.LOCALSEND_TARGET_IP = ""
        recipe_session.clear()

    # Timer set: deterministic confirmation, timer actually set
    pipeline.init(make_backend("set a pasta timer for 10 minutes"))
    r = pipeline.run_pipeline("/nonexistent.wav")
    assert r["response"] == "Pasta timer set for 10 minutes.", r
    active = turn.B.timers.list_active()
    assert len(active) == 1 and active[0]["label"] == "pasta timer", active
    assert active[0]["kind"] == "timer" and active[0]["name"] == "pasta", active
    turn.B.timers.cancel_all()

    # Alarm set: distinct kind, deterministic clock-time confirmation
    pipeline.init(make_backend("set an alarm for 7 am"))
    r = pipeline.run_pipeline("/nonexistent.wav")
    assert r["response"].startswith("Alarm set for 7 AM"), r
    a = turn.B.timers.list_active()
    assert len(a) == 1 and a[0]["kind"] == "alarm", a
    turn.B.timers.cancel_all()

    # Recurring alarm
    pipeline.init(make_backend("set an alarm for 6:30 every weekday"))
    r = pipeline.run_pipeline("/nonexistent.wav")
    assert r["response"] == "Alarm set for 6:30 AM every weekday.", r
    assert turn.B.timers.list_active()[0]["repeat"] == "weekdays"
    turn.B.timers.cancel_all()

    # Multi-turn timer flow on one backend (shared TimerManager).
    be = make_backend("")
    pipeline.init(be)

    def in_conv(text):
        be.transcribe = lambda p, _t=text: {"text": _t, "time_s": 0.0, "confidence": 1.0}
        return pipeline.run_pipeline("/nonexistent.wav")

    in_conv("set a tea timer for 3 minutes")
    r = in_conv("cancel my tea timer")
    assert r["response"] == "Cancelled the tea timer." and "streaming" not in r, r
    assert turn.B.timers.list_active() == []

    in_conv("set a rice timer for 10 minutes")
    r = in_conv("add 5 minutes to the rice timer")
    assert "15 minutes left" in r["response"], r

    r = in_conv("how much time is left on the rice timer")
    assert "rice timer" in r["response"] and "left" in r["response"], r
    turn.B.timers.cancel_all()

    # Telling timers apart: two identical 5-minute timers, by ordinal, by
    # length, "which one?" follow-ups, "the other one", "it".
    def say(text):
        be.transcribe = lambda p, _t=text: {"text": _t, "time_s": 0.0, "confidence": 1.0}
        return pipeline.run_pipeline("/nonexistent.wav", conversation_id="convT")["response"]

    assert say("set a timer for 5 minutes") == "Timer set for 5 minutes."
    assert say("set a timer for 5 minutes") == \
        "Timer set for 5 minutes. That's your second 5-minute timer."
    assert say("how much time is left") == ("You've got your first 5-minute timer at 5 minutes, "
                                            "and your second 5-minute timer at 5 minutes.")
    assert say("how long on the second one") == "Your second 5-minute timer has 5 minutes left."
    assert say("cancel the 5 minute timer") == ("You have two 5-minute timers. Which one? The first, "
                                                "with 5 minutes left, the second, with 5 minutes left, or both?")
    assert say("never mind") == "Okay, I'll leave them."
    assert len(turn.B.timers.list_active()) == 2
    say("cancel the timer")
    assert say("the second one") == "Cancelled the second 5-minute timer."
    assert say("how much time is left") == "Your timer has 5 minutes left."
    turn.B.timers.cancel_all()

    # Length as an identifier, even after adding time; add no longer sums lengths
    say("set a timer for 5 minutes")
    say("set a timer for ten minutes")
    assert say("add 2 minutes to the 5 minute timer") == \
        "Added 2 minutes. Your 5-minute timer now has 7 minutes left."
    assert say("how much time is left on the five minute timer") == \
        "Your 5-minute timer has 7 minutes left."
    assert say("cancel the 10 minute timer") == "Cancelled the 10-minute timer."
    assert say("cancel the 3 minute timer") == "I couldn't find a 3-minute timer."
    turn.B.timers.cancel_all()

    # Named timers without the word "timer"; add asks which, answer by name; "it"
    say("set a timer called eggs for 5 minutes")
    say("set a timer named laundry for 45 minutes")
    assert say("how much time is left on eggs") == "Your eggs timer has 5 minutes left."
    assert say("what timers do I have") == \
        "You've got your eggs timer at 5 minutes, and your laundry timer at 45 minutes."
    assert say("add a minute to the timer") == "Which one? The eggs timer or the laundry timer?"
    assert say("the eggs one") == "Added 1 minute. Your eggs timer now has 6 minutes left."
    assert say("give it 2 more minutes") == "Added 2 minutes. Your eggs timer now has 8 minutes left."
    assert say("cancel the other timer") == "Cancelled the laundry timer."
    say("set a timer for 1 minute")
    assert say("cancel the timer").endswith("or both?")
    assert say("both") == "Cancelled both."
    assert turn.B.timers.list_active() == []

    # "Which one?" takes its answer without the wake word; the answer doesn't
    def ask(text):
        return pipeline.dispatch_text(text, conversation_id="convT", quiet=True)
    say("set a timer for 5 minutes")
    say("set a timer for 5 minutes")
    r = ask("cancel the timer")
    assert r["response"].startswith("You have two") and r["expects_reply"] is True, r
    r = ask("both")
    assert r["response"] == "Cancelled both." and not r.get("expects_reply"), r

    # A new request while a "which one?" is pending routes normally
    say("set a timer for 5 minutes")
    say("set a timer for 5 minutes")
    say("cancel the timer")
    assert say("add milk to the shopping list").startswith("Added milk")
    assert "convT" not in timers_skill._pending_timer_choice
    turn.B.timers.cancel_all()

    # Alarms: named, by clock, time until, cancel by answer
    assert say("set an alarm for 7 am called gym").startswith("Gym alarm set for 7 AM")
    say("set an alarm for 8 am")
    r = say("when is my gym alarm")
    assert r.startswith("Your gym alarm is set for 7 AM") and "from now." in r, r
    r = say("how much time until my 8 am alarm")
    assert r.startswith("Your alarm is set for 8 AM") and "from now." in r, r
    assert say("cancel the alarm") == "Which one? The gym alarm, the 8 AM alarm, or both?"
    assert say("the gym one") == "Cancelled the gym alarm."
    assert [a["hour"] for a in turn.B.timers.list_active()] == [8]
    say("set a timer for 5 minutes")
    assert say("cancel all alarms") == "Cancelled the 8 AM alarm."     # timers untouched
    assert say("how much time is left") == "Your timer has 5 minutes left."
    turn.B.timers.cancel_all()

    # Reminder flow: payload survives set -> status -> cancel
    r = in_conv("remind me to move the laundry in 40 minutes")
    assert r["response"] == "Okay, I'll remind you to move the laundry in 40 minutes.", r
    row = turn.B.timers.list_active()[0]
    assert row["kind"] == "reminder" and row["message"] == "move the laundry", row
    r = in_conv("what are my reminders")
    assert "move the laundry" in r["response"], r
    r = in_conv("cancel the laundry reminder")
    assert "aundry" in r["response"] and turn.B.timers.list_active() == [], r

    # Under-specified reminder: Antigua asks the time, then sets it from the
    # answer on the next turn (same conversation_id, like the satellite sends).
    def cturn(text, cid="convR"):
        be.transcribe = lambda p, _t=text: {"text": _t, "time_s": 0.0, "confidence": 1.0}
        return pipeline.run_pipeline("/x.wav", conversation_id=cid)

    r = cturn("remind me to call the dentist tomorrow")
    assert "what time" in r["response"].lower() and "tomorrow" in r["response"].lower(), r
    assert turn.B.timers.list_active() == [], r  # nothing set yet
    assert r["expects_reply"] is True, r                # answered without the wake word
    r = cturn("3 pm")
    assert r["response"] == "Okay, I'll remind you to call the dentist at 3 PM tomorrow.", r
    assert not r.get("expects_reply"), r
    row = turn.B.timers.list_active()[0]
    assert row["kind"] == "reminder" and row["hour"] == 15, row
    turn.B.timers.cancel_all()

    # ...and the user can back out of the time prompt
    cturn("remind me to call the plumber on friday", cid="convR2")
    r = cturn("never mind", cid="convR2")
    assert r["response"] == "Okay, no reminder." and turn.B.timers.list_active() == [], r

    # No time / no length: Antigua asks, the answer sets it
    r = cturn("set a timer", cid="convS")
    assert r["response"] == "For how long?" and r["expects_reply"] is True, r
    assert cturn("10", cid="convS")["response"] == "Timer set for 10 minutes."
    assert cturn("start a pasta timer", cid="convS")["response"] == "How long for the pasta timer?"
    assert cturn("seven minutes", cid="convS")["response"] == "Pasta timer set for 7 minutes."
    assert cturn("set an alarm", cid="convS")["response"] == "For what time?"
    assert cturn("7 am", cid="convS")["response"].startswith("Alarm set for 7 AM")
    cturn("wake me up", cid="convS")
    assert cturn("never mind", cid="convS")["response"] == "Okay, never mind."
    turn.B.timers.cancel_all()

    # Taking time off, bare "add a minute", pause / resume
    T = "convP"
    cturn("set a pasta timer for 10 minutes", cid=T)
    assert cturn("take 2 minutes off the timer", cid=T)["response"] == \
        "Took off 2 minutes. Your pasta timer now has 8 minutes left."
    assert cturn("add five more minutes", cid=T)["response"] == \
        "Added 5 minutes. Your pasta timer now has 13 minutes left."
    assert cturn("take 20 minutes off", cid=T)["response"] == "Your pasta timer only has 13 minutes left."
    assert cturn("pause the timer", cid=T)["response"] == "Paused. Your pasta timer has 13 minutes left."
    assert cturn("how much time is left", cid=T)["response"] == \
        "Your pasta timer is paused with 13 minutes left."
    assert cturn("pause the timer", cid=T)["response"] == "That timer is already paused."
    assert cturn("resume the timer", cid=T)["response"] == "Resumed. Your pasta timer has 13 minutes left."
    turn.B.timers.cancel_all()

    # "Cancel my alarm" with two set asks instead of cancelling both
    cturn("set an alarm for 6 am every weekday", cid=T)
    cturn("set an alarm for 8 am", cid=T)
    assert cturn("cancel my alarm", cid=T)["response"] == \
        "Which one? The 6 AM alarm, the 8 AM alarm, or both?"
    assert cturn("the 8 am one", cid=T)["response"] == "Cancelled the 8 AM alarm."
    # a question while "which one?" is pending is answered, not taken as the answer
    cturn("set an alarm for 9 am", cid=T)
    cturn("cancel the alarm", cid=T)
    # (both alarms still set; listed in firing order, which depends on the day)
    r = cturn("what time is my alarm", cid=T)["response"]
    assert r.startswith("You've got an alarm for ") and "6 AM every weekday" in r and "9 AM" in r, r
    turn.B.timers.cancel_all()

    # Skip one day of a repeating alarm; change and move alarms
    cturn("set an alarm for 6 am every day", cid=T)
    tomorrow = dt.datetime.now(tz=dt.UTC).astimezone().date() + dt.timedelta(days=1)
    r = cturn("skip tomorrow's alarm", cid=T)["response"]
    assert r.startswith("Okay, I'll skip tomorrow's 6 AM alarm. The next one is 6 AM"), r
    assert turn.B.timers.list_active()[0]["skip"] == [tomorrow.isoformat()]
    assert cturn("change my alarm to 6:30", cid=T)["response"].startswith(
        "Okay, your alarm is now set for 6:30 AM every day")
    assert cturn("push my alarm back 15 minutes", cid=T)["response"].startswith(
        "Okay, your alarm is now set for 6:45 AM every day")
    r = cturn("move tomorrow's alarm to 8", cid=T)["response"]
    assert r == "Okay, just tomorrow, your 6:45 AM alarm will be at 8 AM.", r
    assert sorted(a["hour"] for a in turn.B.timers.list_active()) == [6, 8]
    turn.B.timers.cancel_all()
    cturn("set an alarm for 7 pm", cid=T)
    assert cturn("change my alarm to 7:30", cid=T)["response"].startswith(
        "Okay, your alarm is now set for 7:30 PM")
    turn.B.timers.cancel_all()
    assert cturn("change my alarm to 7", cid=T)["response"].startswith("Alarm set for 7 AM")
    turn.B.timers.cancel_all()

    # Something ringing: "stop" silences it (not the music); snooze silences too
    sent = []
    real_publish = settings.mqtt_publish
    settings.mqtt_publish = lambda topic, payload: sent.append(topic)
    try:
        timers_skill.note_alarm_fired("pasta timer", "timer", None, "f1")
        assert cturn("stop", cid=T)["response"] == "Okay." and "antigua/alarm_stop" in sent, sent
        assert cturn("stop", cid=T)["response"] != "Okay."          # nothing ringing now
        timers_skill.note_alarm_fired("pasta timer", "timer", None, "f2")
        timers_skill.note_alarm_ack("f2")                               # wake word silenced it...
        assert cturn("turn it off", cid=T)["response"] == "Okay."   # ..."stop" still means it
        timers_skill.note_alarm_fired("call mom", "reminder", "call mom", "f3")
        sent.clear()
        assert cturn("snooze 10 more minutes", cid=T)["response"] == "Snoozing for 10 minutes."
        assert "antigua/alarm_stop" in sent, sent
        row = turn.B.timers.list_active()[0]
        assert (row["kind"], row["message"]) == ("reminder", "call mom"), row   # rings as itself
    finally:
        settings.mqtt_publish = real_publish
    turn.B.timers.cancel_all()

    # Garbage on a follow-up turn ends silently
    r = run("uh", follow_up=True)
    assert r["end_conversation"] is True and r["response"] == "", r

    # No words at all (false wake word on music) ends silently too
    r = run("")
    assert r["end_conversation"] is True and r["response"] == "", r

    # Garbage after a fresh wake word is a false wake too: no words, just the
    # chat-end cue (when the server has one)
    r = run("uh")
    assert r["end_conversation"] is True and r["response"] == "", r
    cue_dir = Path(tempfile.mkdtemp(prefix="antigua_cue_"))
    (cue_dir / "chat_end.wav").write_bytes(b"RIFF")
    be = make_backend("uh")
    be.static_audio_dir = cue_dir
    pipeline.init(be)
    assert pipeline.run_pipeline("/x.wav")["audio_file"].endswith("chat_end.wav")
    assert pipeline.run_pipeline("/x.wav", follow_up=True)["audio_file"] == ""

    # After a fresh wake, speech no skill claims must be meant for her
    asked = []
    def addressed(answer):
        def check(heard, last, after_wake=False):
            asked.append((heard, after_wake))
            return answer
        return check
    be = make_backend("And then I want to do Yoda.")
    be.check_addressed = addressed(False)
    pipeline.init(be)
    r = pipeline.run_pipeline("/x.wav")
    assert r["end_conversation"] is True and r["response"] == "", r
    assert asked == [("And then I want to do Yoda.", True)], asked
    be.check_addressed = addressed(True)
    assert pipeline.run_pipeline("/x.wav")["response"] == "Okay.", "addressed: the model answers"
    asked.clear()
    pipeline.run_pipeline("/x.wav", follow_up=True)   # answering her question: not re-checked
    be = make_backend("set a pasta timer for 10 minutes")   # a skill: never checked
    be.check_addressed = addressed(False)
    pipeline.init(be)
    assert pipeline.run_pipeline("/x.wav")["response"].startswith("Pasta timer"), "skill runs"
    assert asked == [], asked
    turn.B.timers.cancel_all()

    # Roku without the capability: spoken refusal, no crash (fallback path)
    r = run("mute the tv")
    assert r["response"] == "I can't control the TV right now.", r

    # Govee without the capability
    r = run("turn on the chandelier")
    assert r["response"] == "I can't control the lights right now.", r

    # Music without Music Assistant (no token): spoken refusal
    r = run("play Beyonce")
    assert r["response"] == "I can't play music right now.", r

    # TV + Govee through MCP, against a fake hub that records tool calls.
    from antigua_core.home_control import HomeControl
    from antigua_core.mcp_client import McpResult

    class _FakeHub:
        def __init__(self, roku_ok=True, atv_ok=True):
            self.calls, self.roku_ok, self.atv_ok = [], roku_ok, atv_ok
            self.power, self.playing = "On", {"title": "Pots & Pans", "state": "Playing",
                                              "position": 1828, "total_time": 3618, "app_name": "TV"}

        def get(self, name):
            return object()

        def call(self, server, tool, arguments=None, timeout=None):
            self.calls.append((server, tool, arguments or {}))
            if server == "roku":
                return McpResult(ok=True, text="Successfully sent." if self.roku_ok else "Failed to send.")
            if server == "appletv":
                if not self.atv_ok:
                    return McpResult(ok=False, text="Could not establish a full connection")
                if tool == "list_apps":
                    return McpResult(ok=True, text='[{"name": "Netflix", "bundle_id": "com.netflix.Netflix"},'
                                                   ' {"name": "Disney+", "bundle_id": "com.disney.disneyplus"}]')
                if tool == "get_volume":
                    return McpResult(ok=True, text="42.0")
                if tool == "power_state":
                    return McpResult(ok=True, text=self.power)
                if tool == "now_playing":
                    return McpResult(ok=True, text=json.dumps(self.playing))
                return McpResult(ok=True, text="Done")
            return McpResult(ok=True, text='{"ok": true, "transport": "lan"}')

    home_cfg = {
        "living_room_tv": {
            "appletv_device": "Living Room",
            "providers": {"power": ["appletv"], "volume": ["appletv"], "mute": ["appletv"],
                          "apps": ["appletv"], "navigation": ["appletv"],
                          "playback": ["appletv"], "inputs": ["roku"]},
            "inputs": {"playstation 5": "InputHDMI1"}},
        "govee": {"devices": {"hallway-1": "H1", "hallway-2": "H2", "tv-bar": "TB"}},
    }

    def home_run(text, hub, cfg=home_cfg):
        be = make_backend(text)
        be.home = HomeControl(hub, cfg)
        pipeline.init(be)
        return pipeline.run_pipeline("/x.wav")

    LR = {"device": "Living Room"}
    hub = _FakeHub()
    r = home_run("turn on the tv", hub)
    assert r["response"] == "Turning on the Living Room TV", r
    assert hub.calls == [("appletv", "turn_on", LR)], hub.calls
    hub.calls.clear()
    home_run("turn the apple tv off", hub)
    assert hub.calls == [("appletv", "turn_off", LR)], hub.calls
    hub.calls.clear()
    home_run("tv volume down", hub)
    assert hub.calls == [("appletv", "volume_down", LR)], hub.calls
    hub.calls.clear()
    home_run("go back on the tv", hub)
    assert hub.calls == [("appletv", "navigate", {"direction": "menu", **LR})], hub.calls
    hub.calls.clear()
    r = home_run("pause the tv", hub)
    assert r["response"] == "Pausing the Living Room TV", r
    assert hub.calls == [("appletv", "pause", LR)], hub.calls
    # Skipping, with and without an amount; restarting seeks to 0
    hub.calls.clear()
    r = home_run("skip ahead 2 minutes on the tv", hub)
    assert r["response"] == "Skipping ahead 2 minutes", r
    assert hub.calls == [("appletv", "skip_forward", {"seconds": 120, **LR})], hub.calls
    hub.calls.clear()
    r = home_run("rewind the tv", hub)
    assert r["response"] == "Skipping back 15 seconds", r
    assert hub.calls == [("appletv", "skip_backward", {"seconds": 15, **LR})], hub.calls
    hub.calls.clear()
    r = home_run("start the episode over on the tv", hub)
    assert r["response"] == "Starting it over", r
    assert hub.calls == [("appletv", "set_position", {"position": 0, **LR})], hub.calls
    # Status: title, app and time left; "is the tv on" asks, never turns it on
    hub.calls.clear()
    r = home_run("is the tv on", hub)
    assert r["response"] == "Playing Pots and Pans on Apple TV, about 30 minutes left.", r
    assert [c[1] for c in hub.calls] == ["power_state", "now_playing"], hub.calls
    hub.playing = {**hub.playing, "state": "Paused", "series_name": "Night Shift", "title": "The Long Night",
                   "app_name": "TV", "position": 100, "total_time": 3300}
    r = home_run("what am I watching", hub)
    assert r["response"] == "Paused on Night Shift, The Long Night on Apple TV, about 53 minutes left.", r
    hub.playing = {"title": None, "state": "Idle", "app_name": "Netflix"}
    r = home_run("what's on the tv", hub)
    assert r["response"] == "The Living Room TV is on Netflix, but nothing's playing.", r
    hub.power = "Off"
    hub.calls.clear()
    r = home_run("what's on the tv", hub)
    assert r["response"] == "The Living Room TV is off.", r
    assert [c[1] for c in hub.calls] == ["power_state"], hub.calls
    # Inputs are the Roku's job
    hub.calls.clear()
    r = home_run("switch to the playstation", hub)
    assert r["response"] == "Switching to Playstation 5", r
    assert hub.calls == [("roku", "press_key", {"key_name": "InputHDMI1"})], hub.calls
    for text in ("change the TV to input 3", "change the tv input to 3",
                 "switch the tv to input three", "switch to hdmi 3",
                 "set the TV to HDMI 3.", "turn the TV to HDMI 3."):
        hub.calls.clear()
        r = home_run(text, hub)
        assert r["response"] == "Switching to HDMI 3", (text, r)
        assert hub.calls == [("roku", "press_key", {"key_name": "InputHDMI3"})], (text, hub.calls)
    # Apps resolve against the Apple TV's installed list, launched by bundle ID
    hub.calls.clear()
    r = home_run("open disney plus", hub)
    assert r["response"] == "Opening Disney Plus", r
    assert hub.calls[-1] == ("appletv", "launch_app", {"app": "com.disney.disneyplus", **LR}), hub.calls
    r = home_run("open plex", hub)
    assert r["response"] == "I don't see Plex on the Living Room TV.", r
    # Bare volume: the TV when no music is playing, the music player when it is
    class _FakeMusic:
        def __init__(self, on):
            self.on, self.handled = on, []
        def playing(self):
            return self.on
        def handle(self, intent, rehear=None):
            self.handled.append(intent.action)
            return ""
    for text, action in (("turn it up", "volume_up"), ("too loud", "volume_down")):
        hub = _FakeHub()
        be = make_backend(text)
        be.home, be.music = HomeControl(hub, home_cfg), _FakeMusic(False)
        pipeline.init(be)
        r = pipeline.run_pipeline("/x.wav")
        assert r["action"] == f"tv_{action}" and hub.calls == [("appletv", action, LR)], (r, hub.calls)
        be.music = _FakeMusic(True)
        hub.calls.clear()
        r = pipeline.run_pipeline("/x.wav")
        assert r["action"] == f"music_{action}" and be.music.handled == [action], r
        assert hub.calls == [], hub.calls
    # Second opinion: over music, a short transcript no skill claims is
    # re-transcribed by the careful model; used only if that one routes.
    careful = []
    def run_with(heard, better, on):
        be = make_backend(heard)
        be.music = _FakeMusic(on)
        be.transcribe_careful = lambda p: careful.append(p) or {"text": better, "time_s": 2.0}
        pipeline.init(be)
        return be, pipeline.run_pipeline("/x.wav")
    be, r = run_with("Follow us.", "Pause.", True)
    assert r["action"] == "music_pause" and be.music.handled == ["pause"], r
    careful.clear()
    be, r = run_with("Follow us.", "Pause.", False)           # no music: no second pass
    assert not careful and be.music.handled == [], r
    be, r = run_with("tell me a joke", "tell me a joke", True)  # careful agrees: LLM as usual
    assert careful and be.music.handled == [], r
    careful.clear()

    # Music the patterns don't know: the router restates it and music runs it;
    # a NONE (or no router) leaves the turn to the chat LLM.
    routed = []
    def run_routed(text, command):
        be = make_backend(text)
        be.music = _FakeMusic(False)
        be.route_music_with_llm = lambda tr: routed.append(tr) or command
        pipeline.init(be)
        return be, pipeline.run_pipeline("/x.wav")
    be, r = run_routed("throw on some frank ocean", "play frank ocean")
    assert routed == ["throw on some frank ocean"] and be.music.handled == ["any"], r
    be, r = run_routed("who's your favorite band", None)
    assert be.music.handled == [] and r["response"] == "Okay.", r
    routed.clear()
    be, r = run_routed("set a pasta timer for 10 minutes", "play pasta")   # a skill matched: never asked
    assert not routed and be.music.handled == [], r
    turn.B.timers.cancel_all()
    be, r = run_with("turn on the tv", "x", True)             # already a skill: untouched
    assert not careful, careful
    # Spanish: language picking. Short or unsure clips stay English.
    pick = stt.pick_language
    assert pick({"en": 0.06, "es": 0.94}, "Pon música de Bad Bunny") == "es"
    assert pick({"en": 0.72, "tr": 0.16, "es": 0.01}, "Pause.") == "en"
    assert pick({"en": 0.02, "es": 0.95}, "Pausa.") == "en"            # one word
    assert pick({"en": 0.02, "es": 0.95}, "Pausa.", prefer="es") == "es"  # already Spanish
    assert pick({"en": 0.30, "es": 0.60}, "qué hora es") == "es"         # Spanish words carry it
    assert pick({"en": 0.30, "es": 0.60}, "the hora") == "en"            # not confident
    # forced-English transcripts that kept the Spanish, language ID silent
    assert pick({}, "Apaga las luces de la sala.") == "es"
    assert pick({}, "¿Qué hay de nuevo en las noticias hoy?") == "es"
    # English with Spanish names or titles stays English
    for text in ("Play La Vida es un Carnaval", "How far is San Antonio?",
                 "Who is Jorge Ramos?", "Por favor, play Despacito.", "Play El Perdón by Nicky Jam"):
        assert pick({"en": 0.9, "es": 0.05}, text) == "en", text
        assert pick({}, text) == "en", text
    # a Spanish conversation goes back to English on a clearly English clip
    assert pick({"en": 0.95, "es": 0.02}, "Qué tiempo hace", prefer="es") == "en"
    assert pick({}, "Okay", prefer="es") == "es"                          # no answer: stay
    assert pick({"tr": 0.9, "en": 0.05, "es": 0.02}, "x y z") == "en"
    assert pick({}, "anything") == "en"                                   # CPU fallback
    # the GPU's second look on an unsure clip: Spanish only when it leads clearly
    says = stt.gpu_says_spanish
    assert says({"es": 0.92, "en": 0.06}) and says({"es": 1.0})
    assert not says({"es": 0.46, "en": 0.1, "it": 0.3})                   # under 0.5
    assert not says({"it": 0.6, "es": 0.3}) and not says({"en": 0.97}) and not says({})
    # A Spanish turn reaches the LLM and TTS as Spanish, and the next turn in
    # that conversation asks STT to prefer Spanish.
    be = make_backend("")
    seen = {"prefer": [], "llm": [], "tts": []}
    def transcribe_es(p, prefer=None):
        seen["prefer"].append(prefer)
        return {"text": "cuéntame un chiste", "language": "es", "time_s": 0.0}
    def llm_es(*a, language="en", **kw):
        seen["llm"].append(language)
        yield "Claro."
    _synth = be.synthesize
    be.transcribe, be.ask_llm_stream = transcribe_es, llm_es
    be.synthesize = lambda text, lang="en": seen["tts"].append(lang) or _synth(text)
    pipeline.init(be)
    pipeline.run_pipeline("/x.wav", conversation_id="convES")
    pipeline.run_pipeline("/x.wav", conversation_id="convES")
    assert seen == {"prefer": [None, "es"], "llm": ["es", "es"], "tts": ["es", "es"]}, seen
    be.transcribe = lambda p, prefer=None: {"text": "how are you", "language": "en", "time_s": 0.0}
    pipeline.run_pipeline("/x.wav", conversation_id="convES")   # back to English
    assert seen["llm"][-1] == "en" and "convES" not in conversation_state.languages
    # Spanish commands (Phase 2): run as the English command, answered in
    # Spanish — a template where there is one, else the LLM translation, else
    # English. A command too short for STT's language detection still counts.
    be = make_backend("¿Qué hora es?")
    tts_langs = []
    _synth = be.synthesize
    be.synthesize = lambda text, lang="en": tts_langs.append(lang) or _synth(text)
    be.translate_to_spanish = lambda text: f"(es) {text}"
    pipeline.init(be)
    r = pipeline.run_pipeline("/x.wav", conversation_id="convES2")
    assert r["response"].startswith(("Son las", "Es la", "Es mediod", "Es medianoche")) and tts_langs[-1] == "es", r
    assert conversation_state.languages["convES2"]["lang"] == "es"
    be.transcribe = lambda p, prefer=None: {"text": "¿Cuánto le falta al temporizador?", "time_s": 0.0}
    r = pipeline.run_pipeline("/x.wav")                 # no template for this reply
    assert r["response"].startswith("(es) ") and tts_langs[-1] == "es", r
    be.translate_to_spanish = lambda text: None         # translation failed: English
    r = pipeline.run_pipeline("/x.wav")
    assert not r["response"].startswith("(es)") and tts_langs[-1] == "en", r
    # Ages come from Wikidata birth dates, not stale search snippets, in either
    # language; a lookup that lands on someone else falls through to search.
    class _Topic:
        def __init__(self, title, qid):
            self.title, self.qid = title, qid
    class _Ages:
        people = {"beyonce": ("Beyoncé", "Q36153", "Age: 45"), "selena": ("Selena", "Q41594", "Age at death: 23"),
                  "paris": ("Paris Hilton", "Q47899", "Age: 45")}
        def lookup(self, name, who=None):
            hit = self.people.get(name.lower().replace("é", "e"))
            return _Topic(*hit[:2]) if hit else None
        def age(self, qid):
            return next(a for _, q, a in self.people.values() if q == qid)
    be = make_backend("How old is Beyoncé?")
    be.knowledge = _Ages()
    pipeline.init(be)
    assert pipeline.run_pipeline("/x.wav")["response"] == "Beyoncé is 45 years old."
    be.transcribe = lambda p, prefer=None: {"text": "how old was Selena", "time_s": 0.0}
    assert pipeline.run_pipeline("/x.wav")["response"] == "Selena died at the age of 23."
    be.transcribe = lambda p, prefer=None: {"text": "How old is Paris?", "time_s": 0.0}
    assert "45" not in (pipeline.run_pipeline("/x.wav")["response"] or "")
    be.transcribe = lambda p, prefer=None: {"text": "¿Cuántos años tiene Beyoncé?", "language": "es", "time_s": 0.0}
    be.translate_to_english = lambda text: "How old is Beyoncé?"
    pipeline.init(be)
    assert pipeline.run_pipeline("/x.wav", conversation_id="convES3")["response"] == "Beyoncé tiene 45 años."
    # Mute: remember the level, set 0; unmute restores it (one HomeControl)
    hub = _FakeHub()
    be = make_backend("mute the tv")
    be.home = HomeControl(hub, home_cfg)
    pipeline.init(be)
    assert pipeline.run_pipeline("/x.wav")["response"] == "Muting the Living Room TV"
    be.transcribe = lambda p: {"text": "unmute the tv", "time_s": 0.0, "confidence": 1.0}
    pipeline.run_pipeline("/x.wav")
    assert hub.calls == [("appletv", "get_volume", LR), ("appletv", "set_volume", {"level": 0, **LR}),
                         ("appletv", "set_volume", {"level": 42.0, **LR})], hub.calls
    # Unreachable Apple TV as the only provider: spoken failure, and it's
    # tried again next time (no cooldown without a backup to use instead)
    hub = _FakeHub(atv_ok=False)
    be = make_backend("turn on the tv")
    be.home = HomeControl(hub, home_cfg)
    pipeline.init(be)
    assert pipeline.run_pipeline("/x.wav")["response"].startswith("The Living Room TV did not respond")
    pipeline.run_pipeline("/x.wav")
    assert len(hub.calls) == 2, hub.calls
    # With a backup listed, the backup takes over, and during the cooldown the
    # failed provider is skipped outright
    fb_cfg = {**home_cfg, "living_room_tv": {**home_cfg["living_room_tv"],
              "providers": {"power": ["appletv", "roku"]}}}
    hub = _FakeHub(atv_ok=False)
    be = make_backend("turn on the tv")
    be.home = HomeControl(hub, fb_cfg)
    pipeline.init(be)
    assert pipeline.run_pipeline("/x.wav")["response"] == "Turning on the Living Room TV"
    assert [c[:2] for c in hub.calls] == [("appletv", "turn_on"), ("roku", "power_on")], hub.calls
    pipeline.run_pipeline("/x.wav")
    assert [c[:2] for c in hub.calls[2:]] == [("roku", "power_on")], hub.calls

    # Govee: optimistic reply; each device gets power-on then the setting, by ID.
    import time as _time
    hub = _FakeHub()
    r = home_run("set the hallway lights to 50 percent", hub)
    assert r["response"] == "Setting the hallway lights to 50 percent", r
    for _ in range(50):
        if len(hub.calls) == 4:
            break
        _time.sleep(0.01)
    assert sorted(hub.calls, key=str) == sorted([
        ("govee", "set_power", {"name": "H1", "on": True}),
        ("govee", "set_brightness", {"name": "H1", "level": 50}),
        ("govee", "set_power", {"name": "H2", "on": True}),
        ("govee", "set_brightness", {"name": "H2", "level": 50}),
    ], key=str), hub.calls

    # Alarm flash: snapshot, run the kind's scene, restore white mode.
    class _StateHub(_FakeHub):
        def call(self, server, tool, arguments=None, timeout=None):
            if tool == "get_device_state":
                self.calls.append((server, tool, arguments or {}))
                return McpResult(ok=True, text='{"power": "on", "brightness": 80, "color": '
                                               '{"r": 255, "g": 255, "b": 255}, "color_temp_k": 2700}')
            return super().call(server, tool, arguments, timeout)
    hub = _StateHub()
    flash_cfg = {"govee": {"devices": {"tv-bar": "TB"}, "alarm_flash": {
        "enabled": True, "devices": ["tv-bar"], "seconds": 0,
        "scenes": {"alarm": "Siren", "timer": "Breathe"}}}}
    HomeControl(hub, flash_cfg).govee_flash("reminder")   # no reminder scene → timer's
    TB = {"name": "TB"}
    assert hub.calls == [
        ("govee", "get_device_state", TB),
        ("govee", "set_scene", {**TB, "scene": "Breathe"}),
        ("govee", "set_color_temp", {**TB, "kelvin": 2700}),
        ("govee", "set_brightness", {**TB, "level": 80}),
    ], hub.calls
    hub.calls.clear()
    HomeControl(hub, {"govee": {"devices": {"tv-bar": "TB"}}}).govee_flash("alarm")
    assert hub.calls == [], hub.calls   # off unless alarm_flash.enabled

    # Memory save disambiguation across two turns (same conversation)
    pipeline.init(make_backend("remember that I took ibuprofen"))
    r1 = pipeline.run_pipeline("/x.wav", conversation_id="conv1")
    assert "Alex or Katherine" in r1["response"], r1
    turn.B.transcribe = lambda p: {"text": "Alex", "time_s": 0.0, "confidence": 1.0}
    r2 = pipeline.run_pipeline("/x.wav", conversation_id="conv1")
    assert "I'll remember Alex" in r2["response"] and "ibuprofen" in r2["response"], r2

    # Lists: add (multi-item), query, remove, clear — full roundtrip on one store
    backend = make_backend("add milk, eggs and bread to the shopping list")
    pipeline.init(backend)
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "Added milk, eggs, and bread to your shopping list.", r

    backend.transcribe = lambda p: {"text": "what's on my shopping list", "time_s": 0.0, "confidence": 1.0}
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "On your shopping list: milk, eggs, and bread.", r

    backend.transcribe = lambda p: {"text": "remove eggs from the shopping list", "time_s": 0.0, "confidence": 1.0}
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "Removed eggs from your shopping list.", r

    backend.transcribe = lambda p: {"text": "remove eggs from the shopping list", "time_s": 0.0, "confidence": 1.0}
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "I don't see eggs on your shopping list.", r

    backend.transcribe = lambda p: {"text": "clear the shopping list", "time_s": 0.0, "confidence": 1.0}
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "Cleared 2 items from your shopping list.", r

    backend.transcribe = lambda p: {"text": "what's on my shopping list", "time_s": 0.0, "confidence": 1.0}
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "Your shopping list is empty.", r

    # A named list ("todo") and default ("shopping") don't collide
    backend.transcribe = lambda p: {"text": "add call the vet to my to-do list", "time_s": 0.0, "confidence": 1.0}
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "Added call the vet to your to-do list.", r
    backend.transcribe = lambda p: {"text": "what's on my shopping list", "time_s": 0.0, "confidence": 1.0}
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "Your shopping list is empty.", r

    # Speaker ID: confident match skips the disambiguation turn entirely
    backend = make_backend("remember I took my vitamins", identify_speaker=lambda p: "Katherine")
    pipeline.init(backend)
    r = pipeline.run_pipeline("/x.wav")
    assert "Alex or Katherine" not in r["response"], r
    assert "Katherine" in r["response"] and "vitamins" in r["response"], r

    # An explicit name in the transcript always wins over speaker ID, even
    # when they disagree — the user said who they mean.
    backend = make_backend("remember that Alex took his vitamins", identify_speaker=lambda p: "Katherine")
    pipeline.init(backend)
    r = pipeline.run_pipeline("/x.wav")
    assert "I'll remember Alex" in r["response"], r

    # Safety property: identify_speaker returning None (unconfident/unenrolled)
    # falls through to the existing disambiguation prompt — no new failure mode.
    backend = make_backend("remember I took my vitamins", identify_speaker=lambda p: None)
    pipeline.init(backend)
    r = pipeline.run_pipeline("/x.wav")
    assert "Alex or Katherine" in r["response"], r

    # No identify_speaker capability at all (the fallback server's case) — same
    # disambiguation behavior as before Phase 4, not a crash.
    backend = make_backend("remember I took my vitamins")  # identify_speaker=None (default)
    pipeline.init(backend)
    r = pipeline.run_pipeline("/x.wav")
    assert "Alex or Katherine" in r["response"], r

    # A raising identify_speaker must not take down the pipeline — the
    # transcript still gets answered.
    def _boom(path):
        raise RuntimeError("model exploded")
    backend = make_backend("remember I took my vitamins", identify_speaker=_boom)
    pipeline.init(backend)
    r = pipeline.run_pipeline("/x.wav")
    assert "Alex or Katherine" in r["response"], r

    # Unmatched utterance streams through the LLM tail
    pipeline.init(make_backend("tell me a story", llm_sentences=("Here is a story.",)))
    r = pipeline.run_pipeline("/x.wav")
    assert r["streaming"] is True and r["response"] == "Here is a story.", r

    # A plain joke request comes from the bank, not the model, and lands in
    # the conversation history so a follow-up knows what the joke was.
    b = make_backend("tell me a joke", llm_sentences=("A model-written joke.",))
    remembered = []
    b.remember_exchange = lambda cid, said, reply: remembered.append((cid, said, reply))
    pipeline.init(b)
    r = pipeline.run_pipeline("/x.wav", conversation_id="convJoke")
    assert r["response"] in {j for j, _ in jokes.JOKES}, r
    assert remembered == [("convJoke", "tell me a joke", r["response"])], remembered

    # Multi-sentence answer (speech_stream.ReplySpeaker): a first sentence under 5 words
    # goes out with the next one, the rest as one batched utterance — two
    # synth calls, full text in the response.
    b = make_backend("tell me about rome",
                     llm_sentences=("Rome fell in 476.", "Then came the dark ages.",
                                    "Byzantium lasted longer."))
    synth_calls = []
    _orig = b.synthesize
    b.synthesize = lambda text, lang="en": synth_calls.append(text) or _orig(text)
    pipeline.init(b)
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "Rome fell in 476. Then came the dark ages. Byzantium lasted longer.", r
    assert synth_calls == ["Rome fell in 476. Then came the dark ages.",
                           "Byzantium lasted longer."], synth_calls

    # Weather: the deterministic skill answers via a stub provider, no LLM.
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from antigua_core import weather as w

    class _StubProvider:
        home = w.Location(29.76, -95.37, "America/Chicago", kind="home")

        def get(self, loc=None):
            # "Today" in the forecast's zone, not the host's (CI runs in UTC).
            base = datetime.now(ZoneInfo("America/Chicago")).replace(
                tzinfo=None, hour=9, minute=0, second=0, microsecond=0)
            days = [w.Day(d=base.date() + timedelta(days=i), high_f=90, low_f=70,
                          code=2, rain_pct=70 if i == 0 else 0, sunrise="6:20 AM",
                          sunset="8:20 PM") for i in range(7)]
            hourly = [w.Hour(dt=base + timedelta(hours=h), temp_f=80,
                             rain_pct=70 if 3 <= h <= 8 else 0, code=2)
                      for h in range(48)]
            return w.Forecast(location=self.home, tz="America/Chicago",
                              current=w.Conditions(85, 88, 50, 5, 2),
                              hourly=hourly, days=days)

    be = make_backend("is it going to rain today")
    be.weather_provider = _StubProvider()
    pipeline.init(be)
    r = pipeline.run_pipeline("/x.wav")
    assert "70 percent" in r["response"] and "streaming" not in r, r

    # No provider (fallback backend) + no wttr cache -> graceful, not a crash.
    be = make_backend("is it going to rain today")
    be.weather_provider = None
    be.weather_cache = type("_C", (), {"get": lambda self, *a: None})()
    pipeline.init(be)
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"], r

    # "Play a funny sound" plays one of the downloaded clips as-is (no TTS),
    # and says so when there are none.
    sounds = Path(tempfile.mkdtemp(prefix="antigua_sounds_"))
    be = make_backend("play a funny sound")
    be.static_audio_dir = sounds
    pipeline.init(be)
    assert pipeline.run_pipeline("/x.wav")["response"] == "I don't have any funny sounds yet."
    (sounds / "funny_vine-boom.wav").write_bytes(b"RIFF")
    r = pipeline.run_pipeline("/x.wav")
    assert r["audio_file"] == str(sounds / "funny_vine-boom.wav"), r
    assert r["response"] == "vine boom" and r["action"] == "funny_sound", r

    # Time/date answers (noon, midnight, ...) are covered by tests/test_time_date.py.

    # Confirmation sound needs soundfile, a TTS-host dep (not on the 3.11 satellite).
    try:
        import numpy as np
        import soundfile as sf
    except ImportError:
        print("[skip] confirmation sound: soundfile not installed")
    else:
        _confirmation_sound_checks(sf, np)

    print("PASS — pipeline stub suite")


def _confirmation_sound_checks(sf, np):
    # Confirmation sound attached to timer/alarm set responses
    synth_tmp = Path(tempfile.mkdtemp(prefix="antigua_synth_"))
    def real_wav_synthesize(text, lang="en"):
        p = synth_tmp / f"out_{hash(text) & 0xffffffff}.wav"
        if not p.exists():
            # 1 second of 440 Hz tone at 24000 Hz
            samples = (np.sin(2 * np.pi * 440 * np.linspace(0, 1, 24000)) * 10000).astype(np.int16)
            sf.write(str(p), samples, 24000, subtype="PCM_16")
        return str(p)

    be = make_backend("set a timer for 5 minutes")
    be.synthesize = real_wav_synthesize
    be.static_audio_dir = Path(__file__).parent.parent / "server" / "static_audio"
    pipeline.init(be)
    r = pipeline.run_pipeline("/x.wav")
    assert r["response"] == "Timer set for 5 minutes.", r
    assert r["audio_file"] is not None and r["audio_file"].endswith("_confirmed.wav"), r
    cdata, csr = sf.read(r["audio_file"])
    assert csr == 24000 and len(cdata) > 24000, (csr, len(cdata))   # speech (1s) + pause + jingle
    turn.B.timers.cancel_all()

    # Normal turn does NOT get confirmation sound attached
    be = make_backend("what time is it")
    be.synthesize = real_wav_synthesize
    be.static_audio_dir = Path(__file__).parent.parent / "server" / "static_audio"
    pipeline.init(be)
    r = pipeline.run_pipeline("/x.wav")
    assert r["audio_file"] is not None and not r["audio_file"].endswith("_confirmed.wav"), r


if __name__ == "__main__":
    main()
