"""Antigua's joke bank: hand-picked jokes, told without repeats.

The 4B model can follow a comic structure but rarely lands a punchline, so a
plain "tell me a joke" comes from here instead. The house style is dry:
deadpan observations about everyday things (printers, socks, Houston in
August), anti-jokes, and a few flatly delivered puns. Never about AI, and
never at anyone's expense. Every joke has to work heard aloud, so no puns
that need spelling.

Jokes are dealt like a shuffled deck: none comes back until the whole bank has
been told, and the told list is saved in the data dir so a restart doesn't
reshuffle the deck. "A joke about cats" picks from the jokes tagged for it;
a subject the bank doesn't cover returns None and the LLM writes one.
"""

import json
import logging
import random
import re
import threading
from pathlib import Path

from . import settings

log = logging.getLogger("antigua_core")

# (joke, tags). Tags are singular, lowercase; a subject matches on any word.
JOKES: list[tuple[str, tuple[str, ...]]] = [
    # ── Around the house ──
    ("A fitted sheet can't be folded. It can only be put somewhere and never spoken of again.",
     ("laundry", "sheet", "bed", "chore", "home", "folding")),
    ("Socks go into the dryer as pairs and come out as individuals.",
     ("sock", "laundry", "dryer", "chore", "home")),
    ("Laundry is the only chore that's never technically finished. You're always wearing the next load.",
     ("laundry", "chore", "clothes", "home")),
    ("Every junk drawer has one key. Nobody knows what it opens. Nobody is going to find out.",
     ("junk", "drawer", "key", "home", "organizing")),
    ("Every house has a drawer of cables for devices that no longer exist. It's a museum with no visitors.",
     ("cable", "drawer", "junk", "tech", "home", "charger")),
    ("Flat-pack furniture always comes with two extra screws. Either the factory is generous, or something in the house is about to fall down.",
     ("ikea", "furniture", "home", "diy", "screw", "assembly")),
    ("Tupperware lids and their containers are never in the same place at the same time. Scientists have stopped asking why.",
     ("tupperware", "kitchen", "leftover", "container")),
    ("Batteries come in packs of eight. Every remote takes three.",
     ("battery", "remote", "tv", "home")),
    ("Smoke detector batteries only die at three in the morning. It has never been explained, and it never will be.",
     ("smoke", "detector", "battery", "night", "sleep", "home")),
    ("The microwave has thirty buttons. Everyone uses one of them.",
     ("microwave", "kitchen", "appliance", "home")),
    ("The printer says it's out of cyan. You're printing in black and white. It isn't a negotiation.",
     ("printer", "office", "work", "computer", "tech")),
    ("A paper jam has never once been where the printer says it is.",
     ("printer", "office", "work", "computer", "tech")),
    ("Every phone charger in the house is either too short or in another room.",
     ("phone", "charger", "cable", "home", "tech")),
    ("Stepping on a Lego is one of the few things in life that's exactly as bad as everyone says.",
     ("lego", "toy", "kid", "home", "foot")),
    ("A houseplant is a pet that dies very slowly and doesn't hold it against you.",
     ("plant", "houseplant", "garden", "gardening", "pet", "home")),
    ("Leaf blowers move leaves to a different part of the same yard, very loudly.",
     ("leaf", "yard", "lawn", "fall", "autumn", "noise", "neighbor")),
    ("The robot vacuum has fully mapped the house. Mostly the places where it gets stuck.",
     ("robot", "vacuum", "cleaning", "chore", "home")),

    # ── Food ──
    ("An avocado is ripe for about forty-five minutes, and it happens while you're asleep.",
     ("avocado", "food", "grocery", "fruit", "guacamole")),
    ("Recipes say season to taste. That isn't a measurement. That's a philosophy.",
     ("recipe", "cooking", "cook", "food")),
    ("Prep time, ten minutes, assumes the onion is already chopped and you have four arms.",
     ("recipe", "cooking", "cook", "food", "dinner", "onion")),
    ("Charcuterie is a plate of lunch meat that went to college.",
     ("charcuterie", "food", "snack", "cheese", "party")),
    ("Cauliflower has been rice, pizza crust, and chicken wings. At some point someone should ask cauliflower what it wants.",
     ("cauliflower", "vegetable", "diet", "healthy", "food", "pizza")),
    ("Pumpkin spice contains no pumpkin. It's the spice you would put on a pumpkin, if you had one.",
     ("pumpkin", "spice", "fall", "autumn", "coffee", "october", "season")),
    ("Fun-size candy bars are not more fun. They are smaller. That is the entire difference.",
     ("halloween", "candy", "chocolate", "sweets", "snack", "october")),
    ("Halloween candy bought in September is just candy.",
     ("halloween", "candy", "october", "september", "holiday", "sweets", "snack")),
    ("Coffee doesn't make anyone a morning person. It makes them a person, in the morning.",
     ("coffee", "morning", "sleep", "tired")),
    ("Leftovers last three days, or one smell, whichever comes first.",
     ("leftover", "fridge", "food", "kitchen")),
    ("A bag of chips is mostly air. Technically it's a balloon with a snack in it.",
     ("chips", "chip", "snack", "food", "grocery")),
    ("Microwave popcorn has two settings: not done, and on fire.",
     ("popcorn", "microwave", "snack", "movie", "food")),
    ("A salad is a meal you plan to eat right up until you see the tacos.",
     ("salad", "taco", "diet", "healthy", "food", "lunch")),
    ("Restaurants put the menu on a QR code now. So it's a menu, but you need a phone, and the phone is at two percent.",
     ("restaurant", "menu", "phone", "food", "tech")),
    ("Tipping screens have started showing up at self-checkout. Presumably for the machine.",
     ("tip", "tipping", "checkout", "money", "shopping", "store")),
    ("In Texas, mild salsa is still technically a warning.",
     ("salsa", "spicy", "texas", "food", "mexican", "taco")),

    # ── Phones, screens, work ──
    ("The front-facing camera opening by accident is the most honest photo ever taken.",
     ("phone", "camera", "selfie", "photo", "tech")),
    ("The weekly screen time report doesn't say anything. It doesn't have to.",
     ("phone", "screen", "tech")),
    ("Nobody calls anymore. When the phone rings, it's either an emergency or the car's extended warranty.",
     ("phone", "call", "spam", "car")),
    ("Voicemail is a podcast nobody subscribed to.",
     ("phone", "voicemail", "podcast", "call")),
    ("Every app wants to send notifications. Even the flashlight.",
     ("phone", "app", "notification", "tech")),
    ("Autocorrect is confident in a way most things are not.",
     ("autocorrect", "phone", "text", "texting", "tech")),
    ("A group chat with forty people will produce four hundred messages and zero decisions.",
     ("group", "chat", "text", "texting", "friend", "family", "trip")),
    ("Passwords now need a capital letter, a number, a symbol, and a little piece of your soul.",
     ("password", "computer", "internet", "tech")),
    ("A free trial is just a subscription that hasn't been noticed yet.",
     ("subscription", "streaming", "money", "trial")),
    ("Picking something to stream takes forty-five minutes. Then it's The Office again.",
     ("streaming", "tv", "netflix", "movie", "show", "watch")),
    ("The terms and conditions are the most agreed-to document in history, and nobody has read them.",
     ("terms", "internet", "app", "tech", "contract")),
    ("Wi-Fi is the only utility that goes out exactly when it's being used.",
     ("wifi", "internet", "router", "tech")),
    ("Turning it off and on again has fixed more problems than every manual ever written.",
     ("computer", "tech", "router", "wifi", "manual")),
    ("Reply all has never been pressed on purpose.",
     ("email", "work", "office")),
    ("A quick call is never quick, and is rarely a call. It's a meeting in a disguise.",
     ("meeting", "call", "work", "office")),
    ("Every meeting that should have been an email eventually becomes an email anyway, summarizing the meeting.",
     ("meeting", "email", "work", "office")),
    ("A standing desk is a regular desk you sit at and feel slightly guilty near.",
     ("desk", "work", "office", "home", "fitness")),
    ("Working from home means the commute is twelve feet, and it's still possible to be late.",
     ("work", "remote", "home", "commute", "office")),

    # ── Shopping, money ──
    ("Target is where you go in for paper towels and come out with a lamp.",
     ("target", "shopping", "store", "money")),
    ("Costco is the only place where spending three hundred dollars feels like winning.",
     ("costco", "shopping", "store", "grocery", "money")),
    ("Self-checkout has never accepted a bag on the first try. Unexpected item in the bagging area. The item is the bag.",
     ("self", "checkout", "grocery", "shopping", "store", "bag")),
    ("A garlic press online has four thousand reviews calling it life changing. It presses garlic.",
     ("review", "shopping", "amazon", "online", "kitchen", "garlic")),
    ("Shipping is free if you spend thirty more dollars. That's how free works now.",
     ("shipping", "shopping", "amazon", "online", "money")),

    # ── Health, getting older ──
    ("Injuries in your twenties: skiing accident. Injuries in your forties: slept wrong.",
     ("age", "aging", "old", "sleep", "health", "back", "body", "birthday")),
    ("Past forty, sitting down comes with a sound effect.",
     ("age", "aging", "old", "body", "health", "birthday")),
    ("The dentist asks if you floss. You say yes. Everyone moves on.",
     ("dentist", "floss", "teeth", "health", "doctor")),
    ("A smartwatch will congratulate you for standing up. It's the most supportive thing in the house.",
     ("watch", "smartwatch", "fitness", "exercise", "health", "tech")),
    ("A gym membership is a monthly donation to a building you think about a lot.",
     ("gym", "fitness", "exercise", "workout", "money", "resolution")),
    ("Nothing ages a song faster than hearing it on the classic rock station.",
     ("music", "song", "radio", "age", "aging", "old")),

    # ── Houston, Texas, getting around ──
    ("Houston has two seasons: summer, and one Tuesday in January.",
     ("houston", "texas", "weather", "summer", "winter", "season", "hot", "heat")),
    ("Houston in August doesn't have weather. It has a condition.",
     ("houston", "texas", "weather", "summer", "august", "hot", "heat", "humidity")),
    ("The electric bill this summer was high enough that the power company sent a thank-you card.",
     ("electric", "bill", "money", "summer", "heat", "hot", "houston", "texas", "ac")),
    ("Three things are certain: death, taxes, and construction on I forty-five.",
     ("houston", "texas", "traffic", "construction", "highway", "commute", "driving", "drive", "tax", "car")),
    ("Houston has a freeway twenty-six lanes wide in places, and it is still full.",
     ("houston", "texas", "traffic", "highway", "katy", "freeway", "commute", "driving", "drive", "car")),
    ("Going to Buc-ee's for gas is like going to Disney World for the parking.",
     ("bucees", "texas", "gas", "road", "trip", "car", "driving", "drive")),
    ("The GPS says turn left in five hundred feet, as if anyone knows where five hundred feet is.",
     ("gps", "map", "driving", "drive", "car", "directions")),
    ("A road trip is sitting in a car for six hours so you can sit somewhere else.",
     ("road", "trip", "car", "driving", "drive", "travel", "vacation")),
    ("Airport security takes your water bottle, then sells you the same water for six dollars on the other side.",
     ("airport", "security", "flight", "flying", "travel", "trip", "plane", "water")),

    # ── Pets ──
    ("Dogs see you leave for two minutes and act like you came back from war. Cats see you come back from war and ask about dinner.",
     ("dog", "cat", "pet", "animal")),
    ("Cats knock things off tables to check that gravity still works. So far, it does.",
     ("cat", "pet", "animal", "gravity", "science")),
    ("A cat will always sit on the one piece of paper you need. It's not a coincidence. It's a skill.",
     ("cat", "pet", "animal", "paper", "work")),
    ("A dog will bark at the mail carrier every day for ten years. The mail carrier has never taken anything.",
     ("dog", "pet", "animal", "mail")),

    # ── Calendar ──
    ("The Sunday scaries are just Monday sending a calendar invite you can't decline.",
     ("sunday", "monday", "work", "weekend", "week", "calendar")),
    ("Seven alarms, five minutes apart, is not a plan. It's a negotiation.",
     ("alarm", "snooze", "morning", "sleep", "wake", "clock")),
    ("Daylight saving time is when the entire country agrees to be wrong about what time it is.",
     ("daylight", "time", "clock", "november", "march", "sleep")),
    ("Nobody knows what day it is between Christmas and New Year's. It's just one long day with leftovers.",
     ("christmas", "holiday", "new", "year", "december", "leftover", "calendar")),
    ("A New Year's resolution lasts about as long as the confetti.",
     ("new", "year", "resolution", "january", "holiday", "gym")),

    # ── Dad jokes (2026-12-06): classic groaners, told straight. "Tell me a dad
    # joke" only ever draws from the dad/pun pile, never the model. ──
    ("I'm reading a book about anti-gravity. It's impossible to put down.",
     ('dad', 'pun', 'book', 'reading', 'science')),
    ('Did you hear about the restaurant on the moon? Great food, no atmosphere.',
     ('dad', 'pun', 'restaurant', 'food', 'moon', 'space')),
    ("Why don't skeletons fight each other? They don't have the guts.",
     ('dad', 'pun', 'skeleton', 'halloween', 'fight')),
    ('What do you call a fake noodle? An impasta.',
     ('dad', 'pun', 'pasta', 'noodle', 'food', 'italian')),
    ('I used to hate facial hair, but then it grew on me.',
     ('dad', 'pun', 'beard', 'hair')),
    ('Why did the scarecrow win an award? Because he was outstanding in his field.',
     ('dad', 'pun', 'scarecrow', 'farm', 'award')),
    ("I only know twenty-five letters of the alphabet. I don't know why.",
     ('dad', 'pun', 'alphabet', 'school', 'letter')),
    ('What do you call a bear with no teeth? A gummy bear.',
     ('dad', 'pun', 'bear', 'animal', 'candy')),
    ("Why can't you hear a pterodactyl go to the bathroom? Because the P is silent.",
     ('dad', 'pun', 'dinosaur', 'bathroom')),
    ("I would tell you a joke about construction, but I'm still working on it.",
     ('dad', 'pun', 'construction', 'work')),
    ('What do you call a fish wearing a bowtie? Sofishticated.',
     ('dad', 'pun', 'fish', 'animal')),
    ('Why did the coffee file a police report? It got mugged.',
     ('dad', 'pun', 'coffee', 'morning', 'police')),
    ('How does a penguin build its house? Igloos it together.',
     ('dad', 'pun', 'penguin', 'animal', 'house', 'winter')),
    ("I don't trust stairs. They're always up to something.",
     ('dad', 'pun', 'stairs', 'house')),
    ('What did the ocean say to the beach? Nothing, it just waved.',
     ('dad', 'pun', 'ocean', 'beach', 'summer')),
    ("Why do cows wear bells? Because their horns don't work.",
     ('dad', 'pun', 'cow', 'animal', 'farm', 'car')),
    ("What do you call cheese that isn't yours? Nacho cheese.",
     ('dad', 'pun', 'cheese', 'nacho', 'food', 'snack')),
    ("Why couldn't the bicycle stand up by itself? It was two tired.",
     ('dad', 'pun', 'bike', 'bicycle')),
    ("I'm on a seafood diet. I see food, and I eat it.",
     ('dad', 'pun', 'diet', 'food', 'seafood')),
    ("What did one wall say to the other? I'll meet you at the corner.",
     ('dad', 'pun', 'wall', 'house')),
    ('Why did the math book look so sad? It had too many problems.',
     ('dad', 'pun', 'math', 'book', 'school')),
    ('What do you call a dog that can do magic? A labracadabrador.',
     ('dad', 'pun', 'dog', 'animal', 'magic', 'pet')),
    ('How do you organize a space party? You planet.',
     ('dad', 'pun', 'space', 'party', 'planet')),
    ("Why don't eggs tell jokes? They'd crack each other up.",
     ('dad', 'pun', 'egg', 'breakfast', 'food')),
    ('What do you call a sleeping bull? A bulldozer.',
     ('dad', 'pun', 'bull', 'cow', 'animal', 'farm', 'sleep')),
    ('I told my wife she was drawing her eyebrows too high. She looked surprised.',
     ('dad', 'pun', 'wife', 'marriage', 'makeup')),
    ('What do you call an alligator in a vest? An investigator.',
     ('dad', 'pun', 'alligator', 'animal', 'police')),
    ('Why did the golfer bring two pairs of pants? In case he got a hole in one.',
     ('dad', 'pun', 'golf', 'sport')),
    ('Why did the tomato blush? Because it saw the salad dressing.',
     ('dad', 'pun', 'tomato', 'salad', 'food')),
    ("What's brown and sticky? A stick.",
     ('dad', 'pun', 'stick', 'tree')),
    ('How do you make a tissue dance? You put a little boogie in it.',
     ('dad', 'pun', 'dance', 'tissue', 'sick')),
    ('Why did the cookie go to the doctor? Because it felt crummy.',
     ('dad', 'pun', 'cookie', 'doctor', 'sick', 'dessert')),
    ('What do you call a pile of cats? A meowtain.',
     ('dad', 'pun', 'cat', 'animal', 'pet')),
    ('Why are elevator jokes so classic? They work on so many levels.',
     ('dad', 'pun', 'elevator')),
    ("I asked the gym instructor if he could teach me to do the splits. He said, how flexible are you? I said, I can't make Tuesdays.",
     ('dad', 'pun', 'gym', 'exercise', 'workout')),
    ('What did the grape do when it got stepped on? It let out a little wine.',
     ('dad', 'pun', 'grape', 'wine', 'fruit')),
    ('Why did the picture go to jail? Because it was framed.',
     ('dad', 'pun', 'picture', 'photo', 'jail')),
    ("Want to hear a joke about paper? Never mind, it's tearable.",
     ('dad', 'pun', 'paper', 'office')),
    ('What do you call a factory that makes okay products? A satisfactory.',
     ('dad', 'pun', 'factory', 'work')),
    ('Did you hear about the claustrophobic astronaut? He just needed a little space.',
     ('dad', 'pun', 'astronaut', 'space')),
    ("Why don't oysters donate to charity? Because they're shellfish.",
     ('dad', 'pun', 'oyster', 'seafood', 'beach')),
    ('What do lawyers wear to court? Lawsuits.',
     ('dad', 'pun', 'lawyer', 'court', 'work')),
    ("What's the best time to go to the dentist? Tooth-hurty.",
     ('dad', 'pun', 'dentist', 'teeth', 'time')),
    ("Why did the banana go to the doctor? It wasn't peeling well.",
     ('dad', 'pun', 'banana', 'fruit', 'doctor', 'sick')),
    ('How does a cucumber become a pickle? It goes through a jarring experience.',
     ('dad', 'pun', 'pickle', 'cucumber', 'food')),
    ('What did the janitor say when he jumped out of the closet? Supplies!',
     ('dad', 'pun', 'janitor', 'closet')),
    ("Why did the invisible man turn down the job offer? He couldn't see himself doing it.",
     ('dad', 'pun', 'job', 'work')),
    ('I got a job at a bakery because I kneaded dough.',
     ('dad', 'pun', 'bakery', 'bread', 'job', 'money', 'work')),
    ('What do you call a cow with no legs? Ground beef.',
     ('dad', 'pun', 'cow', 'animal', 'farm', 'beef')),
    ("Why did the man fall down the well? Because he couldn't see that well.",
     ('dad', 'pun', 'well')),
    ('What kind of shoes do ninjas wear? Sneakers.',
     ('dad', 'pun', 'ninja', 'shoe')),
    ('Why was the broom late? It over-swept.',
     ('dad', 'pun', 'broom', 'chore', 'clean')),
    ('What do you call a lazy kangaroo? A pouch potato.',
     ('dad', 'pun', 'kangaroo', 'animal', 'lazy', 'tv')),
    ('Why did the orange stop halfway up the hill? It ran out of juice.',
     ('dad', 'pun', 'orange', 'fruit', 'juice')),
    ('What do you call a man with a rubber toe? Roberto.',
     ('dad', 'pun', 'name')),
    ("I'm terrified of speed bumps, but I'm slowly getting over it.",
     ('dad', 'pun', 'car', 'driving', 'traffic')),
    ('What did the left eye say to the right eye? Between you and me, something smells.',
     ('dad', 'pun', 'eye', 'nose')),
    ("Why don't seagulls fly over the bay? Because then they'd be bagels.",
     ('dad', 'pun', 'seagull', 'bird', 'bagel', 'breakfast')),
    ('How do you find Will Smith in the snow? You look for the fresh prints.',
     ('dad', 'pun', 'snow', 'winter', 'tv', 'movie')),
    ("What sound does a witch's car make? Broom broom.",
     ('dad', 'pun', 'witch', 'halloween', 'car')),
    ('Why did the student eat his homework? Because the teacher told him it was a piece of cake.',
     ('dad', 'pun', 'school', 'homework', 'cake')),
    ("What's an astronaut's favorite part of a computer? The space bar.",
     ('dad', 'pun', 'astronaut', 'space', 'computer', 'tech')),
    ('Why did the frog take the bus to work? His car got toad.',
     ('dad', 'pun', 'frog', 'animal', 'car', 'work')),
    ("What do you call a can opener that doesn't work? A can't opener.",
     ('dad', 'pun', 'kitchen', 'can')),
    ('My boss told me to have a good day, so I went home.',
     ('dad', 'pun', 'boss', 'work', 'job')),
    ('Why did the belt get arrested? It held up a pair of pants.',
     ('dad', 'pun', 'belt', 'clothes', 'police')),
    ('What do you call a deer with no eyes? No idea.',
     ('dad', 'pun', 'deer', 'animal')),
    ('What do you call a deer with no eyes and no legs? Still no idea.',
     ('dad', 'pun', 'deer', 'animal')),
    ('Why do bees have sticky hair? Because they use honeycombs.',
     ('dad', 'pun', 'bee', 'honey', 'insect', 'hair')),
    ('What did the buffalo say to his son when he left for college? Bison.',
     ('dad', 'pun', 'buffalo', 'animal', 'college')),
    ('Why are ghosts bad liars? Because you can see right through them.',
     ('dad', 'pun', 'ghost', 'halloween')),
    ('Where do young trees go to learn? Elementary school.',
     ('dad', 'pun', 'tree', 'school')),
    ('What do you call a parade of rabbits hopping backwards? A receding hare line.',
     ('dad', 'pun', 'rabbit', 'bunny', 'hair', 'easter')),
    ("Why don't calendars ever win races? Their days are numbered.",
     ('dad', 'pun', 'calendar', 'date', 'time')),
    ('I made a pencil with two erasers. It was pointless.',
     ('dad', 'pun', 'pencil', 'school')),
    ('What do you get when you cross a snowman and a vampire? Frostbite.',
     ('dad', 'pun', 'snowman', 'vampire', 'winter', 'halloween')),
    ('Why did the cow go to outer space? To see the moooon.',
     ('dad', 'pun', 'cow', 'moon', 'space', 'animal')),
    ("What's orange and sounds like a parrot? A carrot.",
     ('dad', 'pun', 'carrot', 'vegetable', 'parrot')),
    ('Why did the barber win the race? He knew a shortcut.',
     ('dad', 'pun', 'barber', 'hair', 'race')),
    ('What did the zero say to the eight? Nice belt.',
     ('dad', 'pun', 'math', 'number')),
    ("Why can't a nose be twelve inches long? Because then it would be a foot.",
     ('dad', 'pun', 'nose', 'foot')),
    ('Why did the chicken join a band? Because it had the drumsticks.',
     ('dad', 'pun', 'chicken', 'music', 'band', 'drum')),
    ("What do you call a boomerang that won't come back? A stick.",
     ('dad', 'pun', 'boomerang')),
    ('Why did the melon jump into the lake? It wanted to be a watermelon.',
     ('dad', 'pun', 'melon', 'fruit', 'lake', 'summer')),
    ('What do sprinters eat before a race? Nothing. They fast.',
     ('dad', 'pun', 'running', 'race', 'sport', 'food')),
    ('What did the duck say when it bought lipstick? Put it on my bill.',
     ('dad', 'pun', 'duck', 'bird', 'shopping')),
    ('How do you get a squirrel to like you? Act like a nut.',
     ('dad', 'pun', 'squirrel', 'animal', 'nut')),
    ('Why did the computer go to the doctor? It had a virus.',
     ('dad', 'pun', 'computer', 'tech', 'doctor', 'sick')),
    ('What do you call a dinosaur that crashes his car? Tyrannosaurus wrecks.',
     ('dad', 'pun', 'dinosaur', 'car')),
    ('I used to play piano by ear, but now I use my hands.',
     ('dad', 'pun', 'piano', 'music')),
    ("Why did the gym close down? It just didn't work out.",
     ('dad', 'pun', 'gym', 'exercise', 'workout')),
    ('Two guys walk into a bar. The third one ducks.',
     ('dad', 'pun', 'bar')),
    ('Did you hear about the cheese factory that exploded? There was nothing left but de-brie.',
     ('dad', 'pun', 'cheese', 'factory')),
    ('Dear Math, grow up and solve your own problems.',
     ('dad', 'pun', 'math', 'school')),
    ('What did the taco say to the tortilla chip? Nacho business.',
     ('dad', 'pun', 'taco', 'nacho', 'food', 'mexican')),
    ("Why don't tacos ever get lonely? They always come in threes.",
     ('dad', 'pun', 'taco', 'food', 'mexican')),
    ('I asked my dog what two minus two is. He said nothing.',
     ('dad', 'pun', 'dog', 'pet', 'math')),
    ('What do you call a pony with a cough? A little hoarse.',
     ('dad', 'pun', 'horse', 'pony', 'sick', 'animal')),
    ("What did the thermostat say to the air conditioner? I've got my eye on you, you're always so cool.",
     ('dad', 'pun', 'thermostat', 'ac', 'summer')),
    ('Why did the mushroom get invited to the party? Because he was a fungi.',
     ('dad', 'pun', 'mushroom', 'party')),
    ('What do you call a belt made of watches? A waist of time.',
     ('dad', 'pun', 'watch', 'belt', 'time')),
    ('Why was the pizza chef so good at his job? He had a lot of pizzazz.',
     ('dad', 'pun', 'pizza', 'chef', 'food')),
    # ── Anti-jokes, deadpan puns, a few nerdy ones ──
    ("Why did the chicken cross the road? It lived on the other side. It was not a big deal.",
     ("chicken", "anti", "classic", "animal", "road")),
    ("A horse walks into a bar. Several people get up and leave, sensing potential danger.",
     ("horse", "anti", "bar", "animal")),
    ("What's red and bad for your teeth? A brick.",
     ("anti", "teeth", "dentist", "brick")),
    ("Knock knock. Who's there? The delivery driver. They've already left. The package is in the rain.",
     ("knock", "anti", "delivery", "package", "amazon", "rain", "shopping")),
    ("What's the best thing about Switzerland? Not sure, but the flag is a big plus.",
     ("dad", "pun", "switzerland", "country", "flag", "geography")),
    ("A man's wife asked him to stop impersonating a flamingo. He had to put his foot down.",
     ("dad", "pun", "flamingo", "bird", "animal", "marriage", "wife")),
    ("Fear of elevators is very common. Most people take steps to avoid them.",
     ("dad", "pun", "elevator", "stairs", "fear")),
    ("Someone asked the librarian for books about paranoia. She whispered, they're right behind you.",
     ("dad", "pun", "library", "book", "reading", "librarian")),
    ("The person who invented the knock-knock joke won the no-bell prize.",
     ("dad", "pun", "knock", "nobel", "prize", "science")),
    ("There are some good chemistry jokes, but all the good ones argon.",
     ("dad", "pun", "science", "chemistry", "nerd")),
    ("A photon checks into a hotel. The clerk asks if it has any luggage. It says no, it's traveling light.",
     ("pun", "science", "physics", "nerd", "hotel", "travel", "light")),
    ("Schrödinger's cat walks into a bar. And doesn't.",
     ("science", "physics", "nerd", "cat", "bar")),
    ("A database query walks into a bar, goes up to two tables, and asks, mind if I join you?",
     ("programming", "programmer", "code", "coding", "computer", "nerd", "tech", "database", "bar")),
    ("Programmers prefer dark mode because light attracts bugs.",
     ("programming", "programmer", "code", "coding", "computer", "nerd", "tech", "bug")),
    ("There's a joke about UDP, but you might not get it.",
     ("programming", "programmer", "computer", "nerd", "tech", "network", "internet")),
]

_KEEP_AFTER_RESHUFFLE = 25   # the most recent ones stay out of a fresh deck
_STOP = {"a", "an", "the", "my", "your", "our", "me", "us", "some", "and", "or", "of", "that", "this", "is", "about"}
_lock = threading.Lock()


def _state_path() -> Path:
    return settings.DATA_DIR / "jokes_told.json"


def _load_told() -> list[str]:
    try:
        return list(json.loads(_state_path().read_text()))
    except (OSError, ValueError):
        return []


def _save_told(told: list[str]) -> None:
    try:
        p = _state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(told))
    except OSError:
        log.warning("Couldn't save told jokes", exc_info=True)


def _words(subject: str) -> set[str]:
    words = set()
    for w in re.findall(r"[a-z]+", subject.lower().replace("-", "").replace("'", "")):
        if w in _STOP:
            continue
        words.add(w)
        if len(w) > 3 and w.endswith("s"):
            words.add(w[:-1])   # cats -> cat, tacos -> taco
    return words


def pick(subject: str | None = None, rng: random.Random | None = None) -> str | None:
    """A joke she hasn't told lately, or None when nothing in the bank fits
    the subject (or every fitting joke is still fresh in memory)."""
    rng = rng or random
    if subject:
        wanted = _words(subject)
        if {"dad", "pun"} & wanted and len(wanted - {"dad", "pun", "joke"}) == 0:
            wanted = {"dad", "pun"}   # "a dad joke", "a pun": the dad/pun pile
        pool = [j for j, tags in JOKES if wanted & set(tags)] if wanted else [j for j, _ in JOKES]
    else:
        pool = [j for j, _ in JOKES]
    if not pool:
        return None
    with _lock:
        told = _load_told()
        fresh = [j for j in pool if j not in told]
        if not fresh:
            if subject and wanted != {"dad", "pun"}:
                return None   # every one about that has been told; the LLM writes one
            # The whole pile has been told (dad jokes never go to the model): reshuffle.
            told = told[-_KEEP_AFTER_RESHUFFLE:]   # deck's done: reshuffle, minus the latest
            fresh = [j for j in pool if j not in told]
        joke = rng.choice(fresh)
        told.append(joke)
        _save_told(told)
    return joke
