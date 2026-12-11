# Antigua — Skills & Capabilities

What Antigua can do and how to ask for it. The wake word is "Alexa". For how
each skill works inside, see [ANTIGUA_SKILLS/](ANTIGUA_SKILLS/README.md).

<!-- capabilities:begin (generated: python3 server/antigua_core/capabilities.py) -->
## At a glance

| Skill | What it does | Try | Limits |
|---|---|---|---|
| Timers, alarms and reminders | Set, check, pause and cancel timers, alarms and reminders. | "set a timer for 10 minutes" |  |
| Music | Play artists, albums, songs and playlists, skip and change the volume, and tell you what song or record is playing. | "play some Norah Jones" |  |
| Podcasts | Play the day's news podcast episode. | "play Up First" |  |
| Ambient sounds | Play rain, thunderstorms, ocean waves, a fireplace, forest, night, jungle, city, library or coffee shop sounds, white, pink and brown noise, or calming music for dogs, nonstop until you stop them or for a set time. | "make rain sounds" |  |
| News headlines | Read you the top headlines, by topic or source, and more on a story. | "what's the news" |  |
| Weather | Tell you the weather and forecast here or in any city, when rain is coming (and say so on its own), and show the radar. | "what's the weather" |  |
| Air quality and pollen | Tell you the air quality and pollen here. | "what's the air quality" |  |
| Thermostat readings | Read the thermostat: the temperature and humidity inside, the setpoint and what the AC is doing, and switch windows-open mode on and off. | "what's the temperature inside" | I can't change the thermostat. The AC controller sets it on its own every half hour. |
| Time and date | Tell you the time anywhere, the date, sunrise and sunset, holidays, and how long until a day. | "what time is it in Tokyo" |  |
| Math and conversions | Do math, unit conversions, tips and currency. | "what's 15 percent of 80" |  |
| Drive times, directions and places | Tell you drive times and traffic from home, put directions on the display, and give a place's address or phone number. | "how far is the airport" |  |
| Store hours | Tell you whether a store or restaurant is open, and its hours. | "is the store open" |  |
| Markets | Tell you stock, index and crypto prices. | "how's the S&P" |  |
| Sports | Tell you scores and schedules. | "did the Astros win" |  |
| Movies | Tell you showtimes nearby, estimate ticket prices, give reviews, and show movie cards on the display. | "what's playing at the movies" |  |
| TV shows | Tell you when a show's next episode is and where it's streaming, and follow shows for you. | "when is the next episode of Severance" |  |
| Living room TV | Turn the living room TV on and off, switch inputs, change the volume, tell you what's on, and skip or rewind. | "turn off the TV" |  |
| Lights | Turn the lights on and off, dim them, and set colors and scenes. | "dim the lights" |  |
| Smart plugs | Turn the smart plugs on and off: the Christmas tree, the garlands and the yard lights. | "turn on the christmas lights" |  |
| Flight tracking | Track a flight by its number, even days ahead, and call out taxiing, takeoff, descent and landing with the landing time, and when to leave for a pickup at Bush or Hobby. | "track United 1234 on Friday" |  |
| Recognizing your voice | Learn to recognize someone's voice in a three-minute guided session, so she knows who's talking and hears them better from across the room; improve it, rename it or remove it; and record someone's voice so she can speak in it (a QR code on the display opens a guided reading on their phone, at the kitchen mic). | "improve voice recognition" |  |
| Switching voices | Speak in another household member's recorded voice, with that person's sense of humour, for the whole house from then on (it becomes the house voice); say which voices there are and whose this is. A newly recorded voice is offered once it's ready. | "what voices do you have" |  |
| Cameras and the front door | Show the cameras on the display, tell you who's at the door, and lock the front door. | "show the front door camera" | I can't open or close the garage door. |
| The kitchen display | Put pictures, the photo clock, people, charts and the dashboard on the kitchen display, and turn the screen. | "show me pictures of puppies" | I can't record memos by voice. They're on the kitchen display, under Memos. |
| Games | Play Tetris on the kitchen display, one or two players, with the controller. | "play tetris" |  |
| Recipes and cooking | Find real recipes, read them step by step, scale them, keep favorites, suggest substitutions, and walk you through how-to guides. | "how do I make cheesecake" |  |
| Sending to your phone | Send a recipe or a list to your phone. | "send my grocery list to my phone" |  |
| Lists | Keep shopping and to-do lists, and read them back. | "add milk to the shopping list" |  |
| Household memory | Remember facts, preferences and when someone last did something, and forget them when you ask. | "remember the wifi password is fish" |  |
| Who's home | Tell you who's home, and remind someone of something when they get home. | "who's home" |  |
| Announcements | Say a message on another room's speaker. | "announce dinner is ready" |  |
| People, history and events | Answer questions about people, places, history and events, tell you who holds a role, and show a person's card on the display. | "who was Ada Lovelace" |  |
| Questions | Answer questions from a live web search. | "who is the CEO of Apple" |  |
| Research | Take on a bigger question, look into it, and come back with the answer. | "research the best time to plant tomatoes" |  |
| About herself | Tell you what I run on, how the servers are doing, and how much power my answers use. | "what model are you" |  |
| The stopwatch, spelling and dice | Run a stopwatch, spell words, flip a coin, roll dice and pick random numbers. | "start a stopwatch" |  |
| Repeat after me | Say back exactly what you say, after "repeat after me". | "repeat after me" |  |
| Funny sounds | Play a funny sound. | "make a funny sound" |  |
| Conversation | Chat, tell jokes, and keep a back-and-forth going without the wake word. | "tell me a joke" |  |

Outside every skill: I can't see your calendar. I can't read or send email. I can't send messages or make calls. I can't order or buy things. I can't track packages.
<!-- capabilities:end -->

---

## Weather

**What she knows**: Current conditions, hourly precipitation, and a 7-day forecast for anywhere — home by default. Deterministic spoken answers (no LLM). Source: Open-Meteo, refreshed every 15 minutes. US severe-weather alerts (NWS) for home are announced unprompted.

**How to ask**:
- "What's the weather?" / "How hot will it get today?"
- "Is it going to rain this afternoon?" / "Any rain this weekend?"
- "Do I need an umbrella?" / "Is it cold out?"
- "What's the forecast for Thursday?" / "...next few days?"
- "Is it warmer than yesterday?" / "When's sunset?"
- "Is it going to get cold tomorrow?" / "When's it gonna get cold?" / "When does it warm up?"
- "What's the low tonight?" / "How hot is it going to be tonight?" (she says so when it won't be)
- "When's the next time it's going to rain?" / "Will it freeze this week?" / "Do I need to cover the plants?"
- "Should I wear a jacket tomorrow?" / "Warm enough for shorts?" / "Will it be windy (humid) tomorrow?"
- "Will it be warmer tomorrow?" / "When's the coldest day this week?" / "Is it going to be nice Saturday?"
- "What's the weather in Denver?" / "...in Hawaii?"

**Limits**: 7 days out (no months or seasons). Alerts are US only. Region/country questions use one representative point.

---

## Timers, Alarms & Reminders

**What she does**: Parses natural language, confirms deterministically (no LLM), and fires a spoken announcement when time is up. Three distinct kinds — timers report time remaining, alarms report a clock time, reminders carry an action phrase she reads back.

**How to ask**:
- "Set a timer for 5 minutes" / "for an hour and a half" / "for two and a half minutes"
- "Set a pasta timer for 10 minutes" / "a 20 minute timer for banana bread"
- "Wake me up at 7" / "at 6:30 tomorrow" / "at 8 on Friday"
- "Set an alarm for 6:45 every weekday" / "every morning at 7" / "every Monday and Thursday at 6"
- "Remind me to move the laundry in 40 minutes" / "remind me to call the dentist at 3 tomorrow"
- "Don't let me forget to take the trash out tonight" / "remind me to take my pills every day at 8"
- "How much time is left?" / "How long on the pasta timer?" / "When's my alarm?" / "What are my reminders?"
- "Add 5 minutes to the timer" / "Reset the timer" / "Cancel my 7 AM alarm" / "Cancel the dentist reminder" / "Cancel everything"
- "Snooze" / "Snooze for 10 minutes" / "Snooze 10 more minutes" (after something rings)
- "Set a timer for 10" (minutes) / "Set a timer" → "For how long?" / "Set an alarm" → "For what time?"
- "Set an alarm for half past six" / "quarter to seven" / "noon" / "6 AM on weekdays" / "Monday through Friday"
- "Take 2 minutes off the timer" / "Add five more minutes" / "Pause the timer" / "Resume the timer"
- "Change my alarm to 7:30" / "Push my alarm back 15 minutes" / "Move tomorrow's alarm to 8" (just that day)
- "Skip tomorrow's alarm" / "Turn off my alarm for tomorrow" (a repeating alarm sits that day out)
- "Remind me to stretch every hour" / "every 30 minutes"
- "Is my alarm set?" / "What time is my alarm?" / "Do I have any alarms tomorrow?"
- "Stop" / "Turn it off" / "I'm up" while something is ringing

**Behavior**:
- Fires: alarm sound + TTS voice ("Your pasta timer is done." / "Good morning, your alarm is going off." / "Reminder: move the laundry.")
- A reminder with no time ("remind me to buy milk") gets "When should I remind you?", and "in 20 minutes", "at 5" or "tomorrow at 9" sets it. A place ("...when I get home") isn't a time: she says so and asks for one.
- Bare daypart words default: morning 8 AM, afternoon 2 PM, evening 7 PM, night/tonight 9 PM.
- If you give a day but no time ("remind me to call the dentist tomorrow"), she asks "What time tomorrow?" and sets it from your answer.
- Rings once (announcement + a 5s bell; a soft chime for reminders). With `repeat_timers` / `repeat_alarms` on in `satellite.yaml`, it rings every 30s until you say the wake word or "stop", for up to 5 minutes. The bell stays short because the mic sits next to the speaker: the wake word is heard in the quiet between rings. `alarm_repeat_seconds` / `alarm_max_seconds` / `alarm_ring_seconds` in `satellite.yaml`
- "Cancel my alarm" with several set asks which one
- Recurring alarms reschedule themselves after each fire
- Multiple timers/alarms supported; survive a server restart (alarm day-labels refresh on reload), and one that came due during a restart still rings if it's under 10 minutes late

---

## Calculator & Conversions

**What she does**: Arithmetic, percentages, tips, and unit/temperature conversions — computed and spoken from pure Python, no LLM. Currency conversion too, using daily reference rates (cached 6 hours).

**How to ask**:
- "What's 12 times 13?" / "100 divided by 4" / "what's 7 minus 12"
- "What's 15% of 80?" / "20 percent off 40 dollars" / "add 20% to 45"
- "What's a 20% tip on a 47 dollar check?" (defaults to 20%)
- "Half of 250" / "three quarters of 200" / "double 1500"
- "How many ml in 2 cups?" / "how many tablespoons in a cup"
- "5 miles in km" / "convert 3 feet to centimeters" / "how many minutes in 2 hours"
- "350 Fahrenheit in Celsius" / "20 C to F"
- "50 dollars in euros" / "how much is 20 pounds in dollars" / "convert 100 yen to dollars"

**Limits**: No algebra, word problems, square roots, or date math — those go to the LLM. Single-unit answers only ("2 cups", not "1 lb 4 oz"). Say "fluid ounce" when you mean volume — plain "ounce" is weight. Currency rates are daily reference rates (not live/tradeable) and cover ~30 common currencies; anything else falls to the LLM.

---

## Drive Times & Traffic

**What she knows**: Drive time by car from home to any business, address, town or saved favorite, and whether traffic is worse than usual (and why). Deterministic, no LLM, no Google. Places come from OpenStreetMap (Photon). Routes come from TomTom with live traffic when a key is set, else OSRM. Live Houston speeds and incidents come from TranStar.

**How to ask**:
- "How long to get to Lowe's on Elm?" / "How long to drive to HEB Oak Hill?"
- "How long to Mel's Diner?" (two nearby, so she asks "which one?"; answer "the Midtown one", "the one by the beltway", "the closer one")
- "How far is Mom's house?" / "What's my ETA to work?"
- "How's traffic to work?" / "How's traffic?" / "Is there traffic on I-10?" / "Any wrecks on 610?"

**Setup**: home and favorites (friends, family, work) go in `server/config/places.yaml`. That file is private: git-ignored, chmod 600, never spoken back or logged. Copy it from `places.example.yaml`. Optional: a free TomTom developer key as `TOMTOM_API_KEY` in `server/config/mcp.env`.

**Limits**: Car only, always from home ("from X to Y" goes to the LLM). Live traffic is Houston-area only, and on the keyless OSRM route it covers only the roads TranStar measures. Elsewhere she says the time is "without live traffic".

---

## Sports Scores

**What she knows**: Live scores, final results, next-game schedules, and season records for NFL, MLB, NBA, and MLS teams — any team in those four leagues, not just the local ones. Formula 1 race results and the next scheduled race (no standings). Deterministic, no LLM. Source: ESPN's public scoreboard API, refreshed every 60 seconds for live scores and every 5 minutes for records/schedules.

**How to ask**:
- "What's the score of the Astros game?" / "Did the Texans win?"
- "Who won the Rockets game last night?" / "How'd the Dynamo do?"
- "When's the next Astros game?" / "When do the Packers play next?"
- "What's the Rockets' record?"
- "Who won the last F1 race?" / "When's the next Grand Prix?"

**Behavior**:
- Any NFL, MLB, NBA or MLS team works by city, full name or nickname.
- A nickname shared by two leagues ("Giants," "Cardinals") isn't guessed at random — naming the sport ("the football Giants," "the baseball Cardinals") picks the right one; left unqualified, it defaults to the NFL team.
- If the score service can't be reached, she says so directly rather than guessing — she'll never make up a score.

**Limits**: No standings/playoff-picture questions yet. No other leagues (NHL, college sports, international soccer beyond MLS). No F1 driver/constructor standings — race results and schedule only.

---

## Movies

**What she knows**: Showtimes at your theaters (the preferred one first, then any within the `movies:` radius), typical ticket prices from your own price table, reviews (Rotten Tomatoes, Metacritic and IMDb via OMDb), theatrical, digital and disc dates, where to stream or rent, cast, roles, director, running time, rating, an actor's movies, and what's coming out. Deterministic, no LLM. Sources: TMDB, OMDb, API Cinéma; keys in `/etc/antigua/media.env`.

**How to ask**:
- "What movies are playing tonight?" / "What's playing at the Cinemark Saturday?"
- "What time is Ebenezer playing tomorrow?" / "Is Hexed playing nearby?"
- "Is Wicked For Good any good?" / "What's the Rotten Tomatoes score for Hexed?"
- "When does Avatar Fire and Ash come out?" / "When is Hexed on digital?" / "Is Sinners on Netflix?"
- "Who's in Hexed?" / "Who plays Elphaba in Wicked?" / "Who directed Oppenheimer?" / "How long is the movie Hexed?"
- "What's Zendaya in?" / "What movies are coming out this weekend?" / "What's new on digital this week?"
- "How much are tickets at the Cinemark?"
- Follow-ups about the same movie: "who's in it", "is it any good", "what about Saturday", "when is it on digital"
- "Let me know when Hexed comes out on digital" / "Add Hexed to my watchlist" / "Remove Hexed from my watchlist"
- "Show me" after a movie answer, or "show me what's playing tomorrow", "show me who's in Hexed", "show me what's Zendaya in", "show me what's coming out this weekend": the answer on PinedaView for a minute (movie, showtimes, person or coming-soon card).

**Behavior**:
- Bare "what's playing" is still the music; a day, a theater or "nearby" makes it movies.
- Formats: `movies.formats` (here XD, then standard; 3D never mentioned). Prices go by day and time: the all-day Tuesday price, the before-4 price, or the evening one, plus the XD upcharge.
- Ticket prices are only ever "typically", from `movies.prices` in server.yaml.
- Watchlist news (a digital date announced, out on digital, now streaming) is told once with the shows' news: after the weekday good morning, or on "what's new on my shows". A movie leaves the list once it's out on digital and told.
- Showtimes come from API Cinéma's free plan (100 requests a week): a fetched day is kept on disk, the preferred theater's today and tomorrow are fetched ahead, and other theaters only when asked.

**Limits**: Showtimes about a week ahead (later only presales). No live prices, seats or buying tickets. Scores only, no review text.

---

## TV Shows

**What she knows**: Any TV show's next and latest episode, how many seasons and episodes it has, when a season starts or ends, whether it's renewed or ended, and what channel or service it's on. Deterministic, no LLM. Source: TVmaze (free, no key), cached for 6 hours.

**How to ask**:
- "When's the next episode of Survivor?" / "Is there a new Severance this week?"
- "How many seasons does Abbott Elementary have?" / "How many episodes are in season 2 of Andor?"
- "When does season 3 of Severance come out?" / "When does Slow Horses come back?"
- "Is The Bear renewed?" / "What channel is Survivor on?"
- Follow-ups about the same show: "is it renewed?", "when's the next one?", "when does season 3 come out?"
- "Follow Severance" / "Let me know when Andor comes back" / "Stop following Severance"
- "What shows am I following?" / "What's new on my shows?"
- "Show me" (after a TV answer) / "Show me the episodes of Survivor": the show on PinedaView for a minute: poster, next episode, the season's episodes.

**Behavior**:
- Followed shows are checked every 6 hours. A new episode today, a season date, a renewal or a show ending is told once: after the weekday good morning, or when asked "what's new on my shows".
- Two shows with the same name: a US network or a streamer wins ("The Office" is NBC's).
- A name TVmaze doesn't know (a podcast) goes to web search instead.

**Limits**: Movies are their own skill (see Movies). "Where is it streaming" names one service, not every one a show is on.

---

## News Headlines

**What she knows**: Latest headlines from Al Jazeera, BBC, Reuters, AP, and NPR. Refreshed every 20 minutes. Reuters and AP retired their public RSS feeds years ago, so those two are sourced via a live Google News search scoped to their own sites rather than a direct feed — same underlying mechanism as topic search below.

**How to ask**:
- "What's in the news?"
- "Give me the headlines"
- "Al Jazeera headlines" / "Reuters headlines" / "AP headlines"
- "News about Ukraine"
- "What's happening in Texas?"
- "Reuters headlines on the Middle East"
- "Tech news" / "business news" / "science news"

**Behavior**:
- Reads up to 5 headlines naturally
- Attributes each to its source ("Al Jazeera reports...", "Reuters says...")
- No commentary or opinions — just the headlines
- Topic and source filtering work together
- If there's genuinely nothing to report (a source has no fresh items, a topic has no matches), she says so plainly rather than guessing — this skill used to hand an empty context to the LLM and let it fill the gap, which once produced a fully invented headline; it now answers "no headlines" directly instead.
- "Sports news" with no team named points you at the dedicated sports-scores skill instead of an empty headline search — name a team or F1 for that.

**Limits**: No general sports-headlines category — ask about a specific team or F1 instead (see Sports Scores).

---

## Volume Control

**What she does**: Turns up/down whatever is playing: the music if any is playing, otherwise the Living Room TV's soundbar (Apple TV, HDMI-CEC). Never her own voice.

**How to ask**:
- "Turn it up"
- "Louder"
- "Too quiet"
- "Turn it down"
- "Speak up"
- "Too loud"

**Behavior**: One step per command on the music player or TV. "Turn the music up" and "tv volume down" target those directly.

---

## Funny Sounds

**What she does**: Plays a random clip from the top 50 of myinstants' US sound effects (vine boom, airhorn, bruh...) at half her speaking volume.

**How to ask**:
- "Play a funny sound"
- "Play another funny sound" / "Make a funny noise"

**Setup**: the clips aren't in git. Download them with `uv run --no-project --with curl_cffi python server/scripts/fetch_funny_sounds.py`. See [ANTIGUA_SKILLS/funny_sound/](ANTIGUA_SKILLS/funny_sound/README.md).

---

## Govee Lights

**What she does**: Controls Govee lights (power, color, brightness, white warmth) through the Govee MCP server, over the LAN when the light allows it and through the Govee cloud otherwise. Works from the backup server too.

**How to ask**:
- "Turn on the hallway lights" / "Turn off all the lights"
- "Set the rope light to purple"
- "Set the chandelier to 5700 kelvin" / "Make the chandelier daylight"
- "Set the hallway lights to warm white"
- "Set the TV lights to 50 percent"
- "Dim the hallway lights"

**Devices**: whatever is listed under `govee.devices` in `server.yaml`, by the names you give them. Groups work too ("hallway lights", "all the lights").

**Behavior**: Confirms immediately; the command reaches the light a moment later (well under a second over LAN, 1–2 seconds via the cloud). If the light or the Govee cloud is unreachable, the failure is only logged, not spoken.

---

## Cameras & Front Door

**What she does**: Shows the Eufy doorbell and garage camera feeds on the display, answers about the front door lock, and reports on doorbell rings and camera activity. Details: [ANTIGUA_SKILLS/security/](ANTIGUA_SKILLS/security/README.md).

**How to ask**:
- "Show me the front door" / "Pull up the garage camera" / "Who's at the door?"
- "Lock the door" — and "did I lock the door?", "is the door locked?", "when did the door get locked?"
- "When did the doorbell ring?" / "Did anyone come by the garage earlier today?"
- "What's the doorbell's battery?" / "How's the garage camera's battery?"

**Behavior**: A doorbell ring puts the front door camera on the display on its own; motion and person detections are only logged. Camera feeds close themselves when the card is dismissed or times out, so a battery camera isn't left streaming. Every lock change, ring and detection is kept in a local log, so "when" questions are answered from here even after Home Assistant's own history is purged.

**Limits**: She can lock the door but **never unlock it** — a mishearing or the TV saying her name must never open the door; "unlock the door" gets an explanation. Primary server only. Cameras and the lock need Home Assistant reachable.

---

## PinedaView (the kiosk screen)

**What she does**: Controls the PinedaView dashboard on the kiosk and answers questions about what's on it. Details: [ANTIGUA_SKILLS/pineda_display/](ANTIGUA_SKILLS/pineda_display/README.md).

**How to ask**:
- "Show me pictures of strawberries" / "Search for photos of red pandas" / "Pictures of vintage cars"
- "Tell me more about picture B" / "What is photo C?" / "Tell me about picture 2"
- "Change the theme to ocean" / "Switch to the groovy theme" / "Random theme" / "What themes are there?"
- "Restart the display" / "Reboot the Pi" (she asks you to say yes first)
- "Turn the screen tall" / "Put the display in landscape" / "Flip the screen over" / "Rotate the screen"
- "Who said this quote?" / "Read the quote" / "Tell me more about this quote"
- "Say the Spanish phrase" / "What's the word of the day?"
- "When was this photo taken?"

**Behavior**: Theme changes stick until you change them again, and each light theme still turns to its night version at sundown. The Spanish phrase plays in the Spanish voice, then the meaning in English, then the Spanish again. Running timers show in the display's small moon card. Image searches fill the display with up to six pictures lettered A, B, C... (ranked, with local cues like "downtown" pinned to the home city); "show me A" (or "make A bigger", or asking about one) opens it full screen and speaks its details, "next" / "previous" step through them, and "no, go back" returns to all of them. A collage stays up 30 seconds, and each picture opened gets another 30.

**Limits**: Only the primary server can reach the display. Photos without a camera date (screenshots, edited images) can't be dated. A reboot takes music and her voice away for about a minute.

---

## Music

**What she does**: Plays Apple Music on the kitchen speaker, or on the living room TV, the soundbar or the bedroom HomePod if you name one, like Alexa.

**How to ask**:
- "Play Beyoncé" (her Essentials) / "Play the album Lemonade" / "Play Halo by Beyoncé"
- "Play Beyoncé's newest album" / "Play Bad Bunny songs from 2021"
- "Play the song that goes …" (sing or say a line)
- "What are the older albums by Toro y Moi?", then "Play the second one"
- "Play Adele in the bedroom" / "Move the music to the soundbar"
- "Pause", "Next song", "Restart the song", "Replay the album", "Repeat this song", "Shuffle", "What song is this?", "Turn the music down"

**Behavior**: Playback controls just happen, with no spoken reply. The music in the kitchen dips while she's listening and talking.

---

## News podcasts (Apple News Today, Up First)

**What she does**: Plays the day's episode of Apple News Today or NPR's Up First on the music speakers.

**How to ask**:
- "Play Apple News Today" / "Play the Apple News podcast"
- "Play yesterday's Apple News Today" / "Play Friday's Apple News" / "Put on the latest Apple News Today"
- "Play Apple News Today on the soundbar"
- "Play Up First" / "Play NPR's Up First" / "Play Saturday's Up First"
- "Stop Apple News" / "Pause the podcast" / "Resume the podcast"

**Behavior**: She plays today's episode. If it isn't out yet (both drop around 5am Central), she plays the latest one instead. On a day with no news episode she asks "Want me to play Friday's?": Apple News Today skips weekends, and Up First's Sunday episode is a long-form story, not the news. Say the wake word and "yes" within a minute. Shows are listed under `podcasts:` in server.yaml. Apple News Today has no RSS feed, so its episodes come from its Apple Podcasts page.

---

## Living Room TV

**What she does**: Controls the living room TV through two MCP servers. The Apple TV ("Living Room") handles power, volume, mute, apps, navigation and play/pause, and reaches the TV itself over HDMI-CEC. The Roku TV handles switching inputs. Works from the backup server too.

**How to ask**:
- "Turn on the TV" / "Turn the Apple TV off"
- "TV volume up" / "Mute the TV"
- "Pause the TV" / "Resume the TV"
- "What's on the TV?" / "What am I watching?" / "Is the TV on?" / "How much is left in this episode?"
- "Skip ahead 2 minutes on the TV" / "Rewind the TV" / "Restart the movie on the TV"
- "TV home" / "Go back on the TV"
- "Open Netflix" / "Put on YouTube on the TV" / "Open Plex"
- "Switch to HDMI 2" / "Switch to the PlayStation" / "Switch to live TV"

**Behavior**: Confirms only after the device acknowledges. If it doesn't answer, she says "The Living Room TV did not respond". For an app that isn't installed on the Apple TV, she says so. "What's on" answers with the title, app and time left ("Playing Pots and Pans on Apple TV, about 30 minutes left."), or says the TV is off. Skipping needs the TV named; a bare "skip ahead 30 seconds" is for music and podcasts. Skipping defaults to 30 seconds ahead and 15 back.

---

## People, History & Events

**How to ask**: "Who was Frida Kahlo?", "Tell me about the Cuban Missile Crisis", "What was Watergate?", "What happened at Chernobyl?", "Quién fue Benito Juárez?"

**Behavior**: A short but substantive overview (3–4 sentences) from the subject's Wikipedia article: who or what, when and where, what they're known for, and one notable detail. Nothing is added that the article doesn't say.

**Who holds a role**: "Who is the president of France", "who was the prime minister of the UK in 1990", "the first president of Mexico", "who are the members of One Direction", "Obama's wife", "who wrote Dune", "who founded Anthropic" — answered from Wikidata (`roles.py`), never from memory. Any relation Wikidata records works: the role is matched against its property names and aliases ("wife" is spouse, "coach" is head coach). "In 1993", "first", "previous" and "current" use the dates on each statement, and an office's whole history ("in 1993 there were three presidents…"). Add "show me" to put the person up on the display. What Wikidata doesn't have goes to search, and the person the answer names becomes the subject only if their article bears it out.

**Who was mentioned**: everyone an answer names is remembered for a while, so "show me Harry" after the One Direction members is Harry Styles, and "how old is he" after "who directed Jaws" (the movies skill) is about Spielberg.

**On the display**: "Show me" (or "show her", "put him on the screen") right after a person or group puts their card up on the kitchen display: the photo full-bleed, key facts from Wikidata, and one row — a band's members, a politician's offices, a musician's albums (covers from MusicBrainz), an artist's works or an actor's films. "Show me who Frida Kahlo was" does both at once. Events and places show pictures instead. Up to five photos take turns: chosen in the background while the answer is spoken, from every Commons photo labelled as them, ranked by how many Wikipedias use it, with repeats (the same photo cropped, the same day's shoot) dropped and non-photos, collages and crowd shots screened out by the local vision model (`photo_pick.py`).

**Follow-ups**: For 15 minutes afterward, wake her and ask about the same subject: "Was she married?", "What's her hometown?", "What are her notable achievements?", "How did it end?", "Tell me more". Answers come from the same article and its Wikidata facts. If the article doesn't cover it, she says she doesn't have that detail.

**Limits**: Role and live questions ("Who is the CEO of…", "Who is playing tonight") go to web search instead.

---

## Recipes

**How to ask**: "How do I make cheesecake?", "Give me a recipe for chicken noodle soup", "Let's bake banana bread", "Chicken noodle soup for 4 people", "Pozole recipe"

**Behavior**: She finds a real recipe online and says where it's from, how many it serves and how long it takes, with a heads-up for long waits like chilling overnight. Then she reads the ingredients (grouped, like "For the crust…") and any special equipment, and asks "Do you have everything?" Recipes are never made up: if she can't find one online, she says so.

**Size**: Ask for "…for 4 people" and the recipe starts scaled to 4. Mid-recipe, "make it for 4", "I'm cooking for 6 people", "double it", "halve it", "back to the original" rescale the amounts; "how many does it serve?" says the current size. She never scales times, temperatures or pan sizes — she says they're from the original recipe, and warns when you may need a bigger or smaller pan. A "for 4" request carries into "another recipe"; a plain "double it" resets with it.

Say "one at a time" and she reads them one by one, waiting for "got it" or "I don't have it".

**Missing something**: "No, I don't have sour cream." She suggests a substitute ("the same amount of plain Greek yogurt. Do you have that?"). Say no and she offers the next one. If nothing works, she tells you it can be left out (a spice, herb or vegetable), or offers to put an essential ingredient on the shopping list and asks whether you want a different recipe.

**Cooking**: "Ready for step one?" Each step ends with "Let me know when you're ready for the next step." Say (with the wake word each time):
- "Next", "I'm ready", "Done": the next step
- "Go back", "Repeat that", "Start over", "Go to step 4"
- "What was step 3?" (reads it without losing your place), "How many steps are left?"
- "How much sugar?", "How long in the oven again?", "What temperature?": answered from the recipe
- "Can I skip the vanilla?", "Is the sour cream really necessary?": the recipe's optional/essential rule, straight
- "How do I know when it's done?", "What's it supposed to look like?": the step's own doneness cue
- "What can I use instead of butter?", "Read the ingredients again"
- "Make it for 4", "Double it", "Halve it", "Back to the original", "How many does it serve?"
- "Another recipe", "Something simpler", "One without nuts"
- "Stop the recipe" / "I'm done cooking"

On a timed step ("bake 45 minutes") she offers to set a timer. While a recipe is on its steps, a bare "next" means the next step; say "next song" to skip music.

**Asking anything else**: "Can I use a hand mixer?", "Why a water bath?", "Can I make this the day before?" — she answers from the recipe she's reading you, plus general kitchen technique. She'll never quote an amount, time, temperature or pan size the recipe doesn't state (a code check, not just a promise); if the recipe doesn't say, she says so.

**Limits**: The recipe stays open for 4 hours after the last thing you said about it. Only one recipe is open at a time, for the whole house. English only for now. The backup server can't look up recipes.

---

## Research

**What she does**: For questions one search can't settle, she runs several searches, reads the store and article pages, and weighs them together. She says one line ("I'll look into that and get back to you"), you can keep using her meanwhile, and the answer comes in about 10–30 seconds.

**How to ask**:
- Say it outright: "Research heat pumps", "look into whether we should get solar", "dig into robot vacuums for pet hair".
- Or ask something research-shaped: "Find the best price on a Ninja Creami", "where's the cheapest place to buy AirPods", "compare the Pixel and the iPhone", "is the Ninja Swirl worth it", "should I get an air fryer or a toaster oven", "Houston's weather patterns over the last 30 years". She may also choose research herself for a buying or comparison question.

**Where the facts come from**: Prices come from the retailer pages she read, with the exact model each price is for. Climate questions use the nearest NOAA weather station's daily record since 1991, added up by decade. She never states a price, number or store that isn't on a page she read (checked in code). Ask "where's that from?" right after to hear her sources.

**Limits**: English only. One research question at a time, and up to 12 an hour. The household's own model does all the thinking (nothing but the searches leaves the house), so a hard comparison gets a short, careful answer rather than a long review.

---

## General Knowledge

**What she knows**: History, science, math, cooking, language, culture, stories — anything from her training data.

**How to ask**: Just ask. "Who was the first president of Mexico?", "Why is the sky blue?", "Tell me a joke."

**Limits**: She doesn't know anything after her training cutoff. For live data (stock prices, traffic), she'll say so briefly.

---

## Conversation Memory

**What she does**: Remembers context across follow-up questions within a conversation window.

**How to use**:
1. Say the wake word, ask a question, and get a response.
2. Say the wake word again within 8 seconds of her finishing.
3. Ask a follow-up without repeating context ("What about the second one?", "Tell me more").

**Limits**: Keeps the last 6 messages, for 5 minutes. After that, the context resets. You have to say the wake word again: plain speech doesn't reopen the mic, which prevents her from hearing and answering herself.

---

## Sleep / End Conversation

**How to end**: Say "thank you", "thanks", "stop", "stop listening", "goodbye", or "that's all".

**Behavior**: She answers briefly ("No problem") and then ends the conversation: no follow-up window, and the next wake word starts fresh.

---

## Lists

**What she does**: Named, shared shopping and to-do lists — add, read, remove, and clear.

**How to use**:
- "Add milk, eggs and bread to the shopping list"
- "What's on my shopping list?"
- "Remove milk from the shopping list"
- "Clear the shopping list"

**Limits**: Voice-only — `/lists` returns JSON but there's no phone-viewable page yet.

---

## Speaker Identification

**What she does**: Recognizes enrolled household members' voices, so a memory request that doesn't name anyone ("remember I took my medicine") skips the "who is this for?" question. A background voice check runs alongside speech recognition and only acts when it's confident.

**How to use**: Nothing changes when you talk to her; it's invisible when it works. Naming someone explicitly ("remember **for Alex** that…") always wins.

**Limits**: Primary server only. People have to be enrolled first (`server/scripts/enroll_speaker.py`); until then, and for anyone who isn't enrolled, she asks who it's for. She never guesses: too-short or low-confidence audio falls back to asking.

---

## Everyday Odds and Ends

**What she does**: Small requests answered in code, no LLM.

**How to ask**:
- "Start a stopwatch" / "What's the stopwatch at?" / "Stop the stopwatch" / "Reset the stopwatch"
- "How do you spell necessary?" (letter by letter)
- "Flip a coin" / "Roll a die" / "Roll two dice" / "Roll a 20-sided die" / "Pick a number between 1 and 10"
- "Repeat that" / "What did you say?" (her last reply, within 10 minutes)
- "What can you do?" / "Help"
- "Mute" / "Unmute" (pauses the music if it's playing, else mutes the TV)
- "Set the volume to 3" (1–10 means tens of percent) / "Volume to 40 percent" (the music if it's playing, else the TV)

**Can't do**: a command no skill can carry out ("text Mom", "what's on my calendar", "set the thermostat to 70", "open the garage door", "order paper towels") gets an honest reason ("I can't send messages or make calls.") instead of a made-up "Got it", or "I can't do that." when there's no specific one. A command in a skill's area that the skill didn't understand ("Start playing music.") is reworded and run when that's harmless, or she says how to ask: never "can't" for something she can do. The wake-word check still runs first, so the TV saying "call now" gets no answer.

**What can you do**: "What can you do?" lists the skills this server has. Questions about one are answered from the list in `server/antigua_core/capabilities.py`: "Are you able to play music?", "What can you do with recipes?", "Can you control the garage door?" (no, and why), "Do you have a calendar?".

---

## Inside the House (thermostat)

**What she knows**: The thermostat's indoor temperature, humidity and setpoint, and whether the AC is cooling, heating or off, from the AC controller's data server (`climate:` in `server.yaml`). It logs every 30 minutes (mode and cooling/heating every 15); an answer more than an hour old says what time it's from.

**How to ask**: "What's the temperature inside?" / "How warm is it in the house?" / "Is the AC on?" / "Is the heat on?" / "What's the AC doing?" / "What's the thermostat set to?" / "How humid is it inside?"

**Windows open mode**: tell her you're opening the windows and the AC controller switches the system off so it doesn't cool or heat the outdoors. It comes back on by itself after an hour and a half (or "for 3 hours"; 12 at most) if nobody says the windows are closed.
- "I'm gonna open the windows" / "We opened the windows" / "I'm opening the windows for 3 hours" / "Turn on windows mode"
- "I'm gonna close the windows" / "I closed the windows" / "Turn off windows mode"
- "Is windows mode on?" / "Are the windows open?"
- While it's on, "Is the AC on?" gets "Off. Windows open mode is engaged to let fresh air into the house without running cooling or heating, until 3:45 PM."

The controller acts at its next half-hourly run, so the AC goes off (or back on) within 30 minutes. She runs the controller's `windows.py` on the same host (`climate.windows_script`); without it she says she can't switch it from here. A bare "open the windows" is something she can't do, so it isn't taken as windows mode.

**Limits**: The AC controller sets the thermostat itself every half hour, so "set the thermostat to 70" gets "I can't change the thermostat". Windows mode is the only switch she has.

---

## Store Hours

**What she knows**: Opening hours for businesses near home, from OpenStreetMap. The place is found the same way as for drive times, so "the Lowe's on Elm" works; with several nearby she answers for the closest and names it.

**How to ask**: "What time does Costco close?" / "Is Target open?" / "How late is Home Depot open?" / "When does Kroger open tomorrow?" / "What are the hours for Mel's Diner?" / "What time does Costco open on Sunday?"

**Limits**: Only stores whose OpenStreetMap entry lists hours (most chains near home do). Holiday hours aren't known. Anything else goes to web search as before.

---

## Markets

**What she knows**: Stock prices (Yahoo Finance), the S&P 500, Dow and Nasdaq, and crypto prices (CoinGecko), with the day's change. After the close she says "closed at".

**How to ask**: "How's the stock market?" / "How's the Dow?" / "How's Apple stock doing?" / "What's Tesla stock at?" / "What's the price of bitcoin?" / "What's ethereum at?"

**Limits**: Plain "how's Apple doing" isn't taken as a stock question; say "stock". Prices can be delayed up to 15 minutes.

---

## Air Quality & Pollen

**What she knows**: The US air quality index for home (Open-Meteo), with a warning if it's forecast to get unhealthy later, and today's pollen level and main allergens (pollen.com).

**How to ask**: "What's the air quality?" / "What's the AQI?" / "What's the pollen count?" / "How bad are allergies today?"

**Limits**: Home only; another city's air goes to web search.

---

## Good Morning

**What she does**: On weekday mornings, when you come back in through the back door, she says "Good morning", your name (`morning.name` in `server.yaml`) and a positive affirmation, once a day. The trigger is the back door's contact sensor in Home Assistant: the first opening after 5 AM is going out, the next one is coming back in, and she speaks 12 seconds after the door shuts. 60 affirmations from published lists (sources in `server/antigua_core/morning.py`), none repeated until all have been said.

**Limits**: Weekdays only, holidays included. Gives up for the day if nobody comes back within 20 minutes. Primary server only (it needs Home Assistant).

---

## Who's Home & Arrival Reminders

Presence is based on the household's phones on the Wi-Fi (`presence:` and
each person's `devices:` in server.yaml; see docs/ios_shortcut.md).

- "Who's home?" / "Is anybody home?" / "Is Alex home yet?"
- "Remind me to take out the trash when I get home": "me" needs a known
  speaker, such as the Ask Antigua shortcut on that person's phone.
- "Tell Katherine dinner's in the fridge when they get home"
- Arrival reminders are spoken in the kitchen about a minute after the
  phone rejoins the Wi-Fi.

---

## Announcements

Antigua says it on another room's speaker (`announce:` in server.yaml) through
Music Assistant: a chime, music lowered, Antigua's voice, music back.

- "Tell the bedroom dinner's ready" / "Announce the movie's starting upstairs"
- "Announce that we're leaving" goes to the bedroom when said in the kitchen,
  and everywhere when it comes from a phone.
- "Tell everyone ...": every room except the one you're in.

---

## Ask Antigua (iPhone, iPad, Mac, Watch)

An iOS Shortcut sends a typed or spoken request to Antigua over the LAN. The
answer comes back to the phone, and every skill above works.
Setup: docs/ios_shortcut.md.

---

## Mesh Federation

When paired with another Antigua node (see [docs/mesh.md](docs/mesh.md)), Antigua shares household memories, personality preferences and lists, and answers home-hardware commands delegated from the other node.

### Delegated Smart Home from Mac
When talking to an Antigua Mac instance, commands targeting physical house hardware (lights, TV, cameras, AC) are delegated over the mesh to the Antigua Home Server:
- "turn off the living room lights" -> delegated to Home Server
- "turn on the TV" -> delegated to Home Server
- "show me the front door camera" -> delegated to Home Server

---

## Not Yet Implemented

- Smart home controls beyond lights, the TV and the front door lock (she can read the thermostat and switch windows open mode, but not change the setpoint)
- Calendar, email, texts and calls
- Mac Shortcuts and Apple Reminders through the mesh (no route sends them to a Mac yet)
- Flight and package tracking
- A custom "Hey Antigua" wake word (the wake word is "Alexa" for now)
