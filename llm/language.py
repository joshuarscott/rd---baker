"""RD.E Language: finds the language of each post and translates it to English.

Function: process_post(post)

Input:
    post (str): the post as it was sent, in any language.
    Sample: "Nou bezwen dlo nan Delmas 60, nou se 200 fanmi."

Output (dict):
    language (str): the language name in English, such as "English", "Haitian Creole" or "Urdu".
    english (str): the post in English (the same text if it is already English).
                   Names of places and people and all numbers stay exactly the same.
    translated (bool): True if the post was not in English and was translated.
    Sample: {"language": "Haitian Creole", "english": "We need water in Delmas 60, we are 200 families.",
             "translated": True}

Raises ValueError if the LLM's answer can't be used.
Test it: python3 llm/language.py      Score it: python3 score.py language
"""
import ollama
import re

# This lets the file work both as "python3 llm/language.py" and as "from llm.language import ...".
if __package__:
    from .utils import read_json
else:
    from utils import read_json

instruction = """You help disaster relief coordinators understand messages
written in different languages. Identify the original language of each
message and translate it into English when needed."""

context = """Follow these rules:
1. Messages may be in English, French, Haitian Creole, Urdu, or other languages.
2. Identify the original language and give its name in English.
3. Translate the entire message without adding or removing information.
4. Keep names of people, streets, buildings, and towns unchanged.
5. Preserve all numbers exactly, including quantities and street numbers.
6. If a message is already English, return it exactly as written.
7. Keep questions as questions and requests as requests.
8. Return only the language and English translation in JSON format.
9. Place names must never be omitted, even when the message is unclear. If you are unsure about a location, copy its original spelling into the English translation instead of guessing.
10. Some messages contain unfamiliar Haitian Creole place names. For example, Pestel is a place in Haiti, not a person's name.
11. Never remove unfamiliar proper nouns from the message. Preserve names even if their meaning is unclear."""

examples = """Example 1:
Post: The road near Pine Street is flooded and 12 cars are stuck.
Output: {"language": "English", "english": "The road near Pine Street is flooded and 12 cars are stuck."}

Example 2:
Post: Il reste 18 personnes près du centre communautaire de Jacmel.
Output: {"language": "French", "english": "There are still 18 people near the community center in Jacmel."}

Example 3:
Post: Gen 35 fanmi ki bezwen manje nan Delmas 60.
Output: {"language": "Haitian Creole", "english": "There are 35 families who need food in Delmas 60."}

Example 4:
Post: ہمیں 25 کمبل اور پینے کا پانی چاہیے۔
Output: {"language": "Urdu", "english": "We need 25 blankets and drinking water."}

Example 5:
Post: Mwen nan Pestel, mwen bezwen manje.
Output: {"language": "Haitian Creole", "english": "I am in Pestel, I need food."}"""

output_format = """Return only valid JSON with exactly two keys:
{
    "language": "the original language name in English",
    "english": "the complete English translation"
}

Both values must be nonempty strings.
Do not include explanations, markdown, or extra keys."""

def build_prompt(post):
    prompt = f"""<instruction>{instruction}</instruction>
<context>{context}</context>
<examples>{examples}</examples>
<output_format>{output_format}</output_format>
<query>Post: {post}
Output:</query>"""
    return prompt


def process_post(post):
    prompt = build_prompt(post)

    for attempt in range(3):
        output = ollama.generate(
            model="llama3.2",
            prompt=prompt,
            format="json",
            options={"num_predict": 500}
        )

        answer = read_json(output.response)

        language = answer.get("language")
        english = answer.get("english")

        if not isinstance(language, str) or not language.strip():
            continue

        if not isinstance(english, str) or not english.strip():
            continue

        language = language.strip()

        if language.lower() == "english":
            return {
                "language": "English",
                "english": post,
                "translated": False
            }

        # Check that every number from the original post
        # still appears in the translation.
        original_numbers = re.findall(r"\d+", post)
        translated_numbers = re.findall(r"\d+", english)

        if not all(
            translated_numbers.count(number) >= original_numbers.count(number)
            for number in set(original_numbers)
        ):
            continue

        return {
            "language": language,
            "english": english,
            "translated": True
        }
    raise ValueError("Could not produce a valid translation")

if __name__ == "__main__":
    post = input("Post: ")
    print(process_post(post))
