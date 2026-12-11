"""What someone reads for "train my voice" (voice_record.py): passages in
English and Spanish, each with a tone, so the cloned voice has range.

Why these: six feelings per language plus quick answers and a serious
heads-up, because a copied voice only has the range it hears. The everyday
update (EN5/ES5) is read twice: it's how Antigua talks most, so it weighs
double in the average. Numbers appear because Antigua says them constantly.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Passage:
    id: str
    lang: str            # "en" | "es"
    tone: str            # the feeling, as a short title
    how: str             # one line of direction
    text: str            # what to read ("" for free talk)
    kind: str = "read"   # "read" | "free"
    max_s: int = 75      # the mic stops by itself after this


PASSAGES: tuple[Passage, ...] = (
    Passage("EN1", "en", "Happy and warm", "A sunny morning. Smile while you say it.",
            "Good morning! It's a beautiful day out there: sunny, seventy-two degrees, and just a "
            "light breeze from the south. The coffee's almost ready, and I already checked: there's "
            "no traffic on the way to school. Oh, and guess what? The package you've been waiting "
            "for arrives this afternoon. Grab a light jacket just in case, because it cools off fast "
            "after sunset. Honestly, I think today's going to be a really good one."),
    Passage("EN2", "en", "Calm and reassuring", "Bedtime. Slow down and keep it soft.",
            "Everything's locked up for the night. The front door, the back door, and the garage are "
            "all closed, and the alarm is set. It might get a little chilly later, so I'll keep the "
            "heat at sixty-eight until morning. Your alarm is set for six forty-five. Take a deep "
            "breath and relax. If anything happens, I'll let you know right away. Sleep well, and "
            "I'll see you tomorrow."),
    Passage("EN3", "en", "Excited", "Big news! Let it show.",
            "No way, they actually did it! The Astros just won the championship! Can you believe it? "
            "Bottom of the ninth, two outs, and he hits it all the way over the wall! The whole "
            "stadium is going crazy right now. Quick, turn on the TV, you've got to see this! What a "
            "game! I'm still shaking! Okay, okay, I need to sit down for a second."),
    Passage("EN4", "en", "Gentle and caring", "Someone had a hard day.",
            "Oh no, I'm so sorry to hear that. That sounds like a really rough day. You don't have "
            "to deal with everything right now. How about I play some quiet music, dim the lights a "
            "little, and you take a few minutes just for yourself? Maybe some tea? Whenever you're "
            "ready, I'm here. We'll figure the rest out together, one thing at a time."),
    Passage("EN5", "en", "Clear and matter-of-fact",
            "The daily update. This is how Antigua talks most, so read it twice, with a short "
            "pause in between.",
            "Here's your update. You have three things on the calendar today: a dentist appointment "
            "at nine thirty, a video call at twelve fifteen, and soccer practice at five, as usual. "
            "The weather looks fine until about four o'clock, when there's a seventy percent chance "
            "of thunderstorms. Your laundry timer has twenty-two minutes left. Should I remind you "
            "before you leave?", max_s=90),
    Passage("EN6", "en", "Playful", "Teasing, with lots of questions.",
            "Hmm, let me think about that. Pizza or tacos? Honestly, why not both? Wait, did someone "
            "just open the fridge again? I see you! Okay, okay, I won't tell anyone. Quick question, "
            "though: do you want me to add ice cream to the shopping list, or should we just pretend "
            "we didn't see that? Your secret's safe with me. Probably."),
    Passage("EN7", "en", "Quick answers",
            "Short replies. Pause for a second between lines, like answering someone each time.",
            "Done.\nOkay, timer set for ten minutes.\nSure thing.\nThe lights are off.\n"
            "It's three fifteen.\nGot it, I added milk to the list.\nSorry, I didn't catch that.\n"
            "Yep, the garage is closed.\nSeventy-one degrees inside.\nGood night!"),
    Passage("EN8", "en", "Serious heads-up", "Calm but firm. Not scary, just: please listen.",
            "Heads up: the garage door has been open for twenty minutes. Do you want me to close it? "
            "Also, there's a severe thunderstorm warning for our area until eight o'clock tonight, "
            "with strong winds and possible hail. It's a good idea to bring the cars inside and keep "
            "the dogs in. I'll let you know as soon as the warning ends."),
    Passage("EN_FREE", "en", "Just talk",
            "One or two minutes about anything: your day, a recipe you like, a trip, a funny story. "
            "Talking without a script is the most natural sample of your voice.",
            "", kind="free", max_s=150),
    Passage("ES1", "es", "Alegre y cálida", "Una mañana bonita. Sonríe mientras lo dices.",
            "¡Buenos días! Qué mañana tan bonita: hay sol, estamos a veintidós grados y corre un "
            "airecito bien rico. El café ya casi está listo, y ya revisé el tráfico: no hay nada de "
            "carros rumbo a la escuela. ¿Y sabes qué? El paquete que estabas esperando llega hoy en "
            "la tarde. Llévate una chamarra ligera por si acaso. ¡Va a ser un día padrísimo!"),
    Passage("ES2", "es", "Tranquila", "Hora de dormir. Despacito y suave.",
            "Ya está todo cerrado por esta noche. La puerta de enfrente, la de atrás y la cochera "
            "están bien cerradas, y la alarma ya quedó puesta. Al rato va a hacer fresquito, así que "
            "voy a dejar la calefacción en veinte grados hasta mañana. Tu despertador está a las "
            "siete menos cuarto. Con calma, respira hondo y descansa. Si pasa cualquier cosa, yo te "
            "aviso. Que duermas muy bien."),
    Passage("ES3", "es", "Emocionada", "¡Noticia grande! Que se note.",
            "¡No manches, sí lo lograron! ¡Ganaron el campeonato! ¿Puedes creerlo? Última entrada, "
            "dos outs, ¡y la mandó hasta afuera del estadio! La gente está gritando como loca. "
            "¡Rápido, prende la tele, tienes que ver esto! ¡Qué jugada! Todavía estoy temblando de "
            "la emoción. Ay, déjame sentarme tantito."),
    Passage("ES4", "es", "Cariñosa", "Alguien tuvo un mal día.",
            "Ay, lo siento mucho. Suena a que fue un día bien pesado. No tienes que resolver todo "
            "ahorita. ¿Qué te parece si pongo música tranquila, bajo un poquito las luces y te tomas "
            "unos minutos para ti? ¿Un tecito, tal vez? Cuando quieras, aquí estoy, con mucho "
            "cariño. Lo demás lo vamos arreglando juntos, poco a poco."),
    Passage("ES5", "es", "Clara e informativa",
            "El resumen del día. Así habla Antigua casi siempre: léelo dos veces, con una pausa "
            "corta en medio.",
            "Aquí va tu resumen. Hoy tienes tres pendientes: cita con el dentista a las nueve y "
            "media, una videollamada a las doce y cuarto, y el entrenamiento de fútbol a las cinco, "
            "como siempre. El clima se ve bien hasta como a las cuatro, cuando hay un setenta por "
            "ciento de probabilidad de tormenta. A la lavadora le quedan veintidós minutos. ¿Quieres "
            "que te avise antes de salir?", max_s=90),
    Passage("ES6", "es", "Juguetona", "Preguntas y bromas.",
            "Mmm, déjame pensarlo. ¿Pizza o tacos? La neta, ¿por qué no los dos? Espérate… ¿alguien "
            "acaba de abrir el refri otra vez? ¡Te estoy viendo! Ya, ya, no le digo a nadie. Pero "
            "una pregunta: ¿agrego helado a la lista del súper, o hacemos como que no vimos nada? Tu "
            "secreto está a salvo conmigo. Bueno, casi."),
    Passage("ES7", "es", "Respuestas rápidas",
            "Cada línea por separado, con un segundo de pausa, como si contestaras a alguien.",
            "Listo.\nOk, puse un temporizador de diez minutos.\nClaro que sí.\nYa apagué las luces.\n"
            "Son las tres y cuarto.\nVa, agregué leche a la lista.\nPerdón, no te entendí.\n"
            "Sí, la cochera está cerrada.\nHay veintiún grados adentro.\n¡Buenas noches!"),
    Passage("ES8", "es", "Aviso serio", "Tranquila pero firme. Sin asustar, solo: pon atención.",
            "Oye, la cochera lleva veinte minutos abierta. ¿Quieres que la cierre? Y otra cosa: hay "
            "una alerta de tormenta fuerte para nuestra zona hasta las ocho de la noche, con vientos "
            "fuertes y posible granizo. Mejor mete los carros y deja a los perros adentro. Te aviso "
            "en cuanto se acabe la alerta."),
    Passage("ES_FREE", "es", "Platica",
            "Uno o dos minutos de lo que quieras: tu día, una receta, un viaje, algo chistoso. "
            "Hablar sin guion es lo que más ayuda a que la voz suene natural.",
            "", kind="free", max_s=150),
)

BY_ID = {p.id: p for p in PASSAGES}


def plan(langs: str) -> list[str]:
    """Passage ids for "en", "es" or "both" (English first)."""
    want = {"en": ("en",), "es": ("es",), "both": ("en", "es")}.get(langs, ("en",))
    return [p.id for lang in want for p in PASSAGES if p.lang == lang]
