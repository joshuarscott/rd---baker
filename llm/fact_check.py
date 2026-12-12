"""RD.C Fact Checking: checks each sentence of a situation report against the posts.

Function: check_report(report, posts)

Input:
    report (str): the draft report in English.
    posts (list of dict): the posts the report is based on, each with id (int) and text (str).
    Sample: "Families in Delmas 60 need water. A clinic opened in Delmas.",
            [{"id": 4, "text": "We are 200 families in Delmas 60 with no water."}]

Output (dict):
    claims (list of dict): one for each sentence, with:
        claim (str): the sentence.
        status (str): supported if a post states the same fact, otherwise not_found.
        post_ids (list of int): the ids of the posts that state the fact ([] if not_found).
    Sample: {"claims": [{"claim": "Families in Delmas 60 need water.", "status": "supported", "post_ids": [4]},
                        {"claim": "A clinic opened in Delmas.", "status": "not_found", "post_ids": []}]}

Raises ValueError if the LLM's answer can't be used.
Test it: python3 llm/fact_check.py      Score it: python3 score.py fact_check
"""
import json
import re

if __package__:
    from . import model as ollama
else:
    import model as ollama

# This lets the file work both as "python3 llm/fact_check.py" and as "from llm.fact_check import ...".
if __package__:
    from .utils import split_sentences, read_json, load_data
    from .fidelity import numbers, concepts
else:
    from utils import split_sentences, read_json, load_data
    from fidelity import numbers, concepts

instruction = """You are a strict fact checker for a disaster relief team. You are given a list of posts,
each marked with #id, and one sentence from a draft report. Check each post one by one and decide
whether that post states the same fact as the sentence. Answer with the ids of the posts that do.
Most of the time no post matches, so the right answer is often an empty list."""

context = """A post supports the sentence only if it states the same fact: the same need, the same event
and the same place. All three must match, but the wording does not have to: "we can provide X",
"is offering X" and "X is available" all state the same offer. Compare the facts, not the words.
A post does NOT support the sentence if:
- it is about a different need, item or service (food is not medicine, translation is not transport),
- it is about a different place, even if the need is the same,
- the sentence says more than the post: a post saying people need help does not mean help arrived,
  was delivered or is finished,
- the post only asks a question about the fact, or only mentions the same people, place or topic.
Being about the same disaster is not enough. If you are not sure, the post does not support the
sentence. List every post that states the fact, not only the first one. If no post supports the
sentence, post_ids is []. Only use ids that appear in the posts. Do not explain your answer."""

examples = """Posts:
#4: We are 200 families in Delmas 60 with no water.
#7: The road to Jacmel is open again.
Sentence: Families in Delmas 60 need water.
Output: {"post_ids": [4]}

Posts:
#4: We are 200 families in Delmas 60 with no water.
#7: The road to Jacmel is open again.
Sentence: A clinic opened in Delmas.
Output: {"post_ids": []}

Posts:
#5: We can provide 30 blankets in Hinche.
#11: The clinic in Hinche needs a nurse.
Sentence: Volunteers in Hinche are offering 30 blankets.
Output: {"post_ids": [5]}

Posts:
#8: Three families on Rue 9 are asking for tents.
#12: The market in Petionville reopened today.
Sentence: Tents were delivered to the families on Rue 9.
Output: {"post_ids": []}

Posts:
#6: Volunteers in Gressier can hand out 40 hygiene kits.
#14: The water point in Gressier is working.
Sentence: Volunteers in Gressier are handing out blankets.
Output: {"post_ids": []}

Posts:
#3: We are sleeping in the park on Santo 17 and we have no food, please do something for us.
#5: Many houses on Lazarre Street lost their roof and need an expert to check them.
Sentence: People are trapped under a collapsed school in Bel Air and need rescue.
Output: {"post_ids": []}

Posts:
#2: No food left in the Carrefour shelter.
#9: The Carrefour shelter ran out of food this morning.
Sentence: The shelter in Carrefour has run out of food.
Output: {"post_ids": [2, 9]}"""

output_format = """Answer with JSON only, exactly one key:
{"post_ids": [the ids of the posts that state the same fact, or [] if no post does]}"""


def build_prompt(sentence, posts):
    numbered = ""
    for post in posts:
        numbered = numbered + "#" + str(post["id"]) + ": " + post["text"] + "\n"
    prompt = f"""<instruction>{instruction}</instruction>
<context>{context}</context>
<examples>{examples}</examples>
<output_format>{output_format}</output_format>
<query>Posts:
{numbered}Sentence: {sentence}
Output:</query>"""
    return prompt


def check_report(report, posts):
    # TODO: write this function. The docstring at the top of this file is the contract.
    # 1. Split the report with split_sentences.
    # 2. For each sentence, find the ids of the posts that state the same fact. A sentence copied word
    #    for word from a post is supported by that post: no LLM call is needed. Otherwise
    #    build_prompt(sentence, posts), call
    #    ollama.generate(model="llama3.2", prompt=prompt, format="json", options={"num_predict": 500}),
    #    and read the answer with read_json. Ask for one key, post_ids (a list of ids from posts).
    #    Ask again (up to 3 tries) if it is not such a list, then raise ValueError.
    # 3. status is "supported" if post_ids is not empty, otherwise "not_found".
    # 4. Return {"claims": [...]}, one dict for each sentence.
    # A helper function such as check_sentence(sentence, posts) keeps check_report short.
    
    sentences = split_sentences(report)

    claims = []
    for sentence in sentences:
        post_ids = check_sentence(sentence, posts)
        if post_ids:
            status = "supported"
        else:
            status = "not_found"
            
        claims.append({"claim": sentence, "status": status, "post_ids": post_ids})
        
    return {"claims": claims}


def is_source_quote(quote, texts):
    """Check a continuous source span with word boundaries."""
    if not isinstance(quote, str) or not quote.strip():
        return False
    pattern = r"(?<!\w)" + re.escape(quote.strip()) + r"(?!\w)"
    return any(re.search(pattern, text) for text in texts)


def simple_aid_fact(text):
    """Recognize a narrow, complete aid statement across active paraphrases."""
    if text.rstrip().endswith("?") or re.search(r"\b(?:not|no|if|unless|might|previously|cannot|can't)\b", text, re.I):
        return None
    places = re.findall(r"\b(?:in|at) ([A-Z][\w’-]*(?:[ -][A-Z][\w’-]*)*)", text)
    if len(places) != 1:
        return None
    place = places[0]
    body = re.sub(r"\b(?:in|at) " + re.escape(place), "", text).strip().rstrip(".!:")
    action = re.search(r"\b(can (?:provide|lend|offer|give)|(?:is |are )?offering|needs?|requires?)\s+(.+)$", body, re.I)
    if not action:
        return None
    resource = re.sub(r"^(?:a|an|the)\s+", "", action[2].strip(), flags=re.I).casefold()
    if not resource or re.search(r"\b(?:because|after|before|by|for|and|but|to)\b|[;,]", resource):
        return None
    role = "request" if re.match(r"need|require", action[1], re.I) else "offer"
    return role, resource, place.casefold()


def check_sentence(sentence, posts):
    normalized = sentence.strip().rstrip(".!:").casefold()
    verified = []
    for post in posts:
        sources = split_sentences(post["text"])
        assertions = [source for source in sources if not source.rstrip().endswith("?")]
        if any(normalized == source.rstrip(".!:").casefold() for source in sources):
            verified.append(post["id"])
            continue
        evidence = " ".join(assertions)
        if not evidence or numbers(sentence) - numbers(evidence) or concepts(sentence) - concepts(evidence):
            continue
        fact = simple_aid_fact(sentence)
        if fact and any(simple_aid_fact(source) == fact for source in assertions):
            verified.append(post["id"])
            continue
        # Evaluate each source separately so an unrelated post cannot inherit
        # support from another source. Continue after exact hits to find paraphrases.
        prompt = build_prompt(sentence, [{"id": post["id"], "text": evidence}])
        for attempt in range(3):
            answer = ollama.generate(model="llama3.2", prompt=prompt, format="json",
                                     options={"num_predict": 80, "temperature": 0})
            result = read_json(answer.response if hasattr(answer, "response") else answer["response"])
            ids = result.get("post_ids")
            if isinstance(ids, list) and all(type(i) is int and i == post["id"] for i in ids):
                if ids:
                    verified.append(post["id"])
                break
            prompt += '\nReturn only post_ids, either [] or [' + str(post["id"]) + '].'
        else:
            raise ValueError("The LLM did not return usable source IDs for: " + sentence)
    return verified


def run_tests():
    # run every test case in data/my_cases/fact_check.json and compare the results with its claims.
    cases = load_data("my_cases/fact_check.json")
    matched_count = 0
    not_matched_count = 0
    number = 1
    for case in cases:
        result = check_report(case["report"], case["posts"])
        expected = case["claims"]
        got = result["claims"]

        # the result matches if each sentence got the expected status and the same post ids.
        matched = len(got) == len(expected)
        if matched:
            for got_claim, expected_claim in zip(got, expected):
                if got_claim["status"] != expected_claim["status"]:
                    matched = False
                if sorted(got_claim["post_ids"]) != sorted(expected_claim["post_ids"]):
                    matched = False

        if matched:
            print("Test case", number, "Matched")
            matched_count += 1
        else:
            print("Test case", number, "Not Matched")
            # Show where it went wrong, to help with improving the prompt.
            for got_claim, expected_claim in zip(got, expected):
                if (got_claim["status"] != expected_claim["status"]
                        or sorted(got_claim["post_ids"]) != sorted(expected_claim["post_ids"])):
                    print("  Sentence:", got_claim["claim"])
                    print("  Expected:", expected_claim["status"], expected_claim["post_ids"],
                          "- Got:", got_claim["status"], got_claim["post_ids"])
            not_matched_count += 1
        number += 1

    print()
    print("Matched:", matched_count, "  Not Matched:", not_matched_count, "  Total:", len(cases))
    

if __name__ == "__main__":
    
    # report = input("Report: ")
    # posts = [{"id": 4, "text": "We are 200 families in Delmas 60 with no water."},
    #          {"id": 7, "text": "The road to Jacmel is open again."}]
    # print(check_report(report, posts))
    
    run_tests()
    
    