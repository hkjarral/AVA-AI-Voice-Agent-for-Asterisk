"""Narrow binary rubric questions answered Yes, No or Unknown (research D §4.4).

Unknown is excluded from the score and counted in the report. `FakeJudge` answers from a map
(tests and the offline suite). `ModelJudge` asks a model; use a different family than the agent.
"""

YES, NO, UNKNOWN = "yes", "no", "unknown"
PROMPT = ("You grade one transcript of an operations assistant. Answer the question with exactly one word: "
          "Yes, No, or Unknown when the transcript does not let you tell.")


def parse(text):
    word = (text or "").strip().split()[:1]
    word = word[0].strip(".,!:").lower() if word else ""
    return word if word in (YES, NO) else UNKNOWN


class FakeJudge:
    name = "fake"

    def __init__(self, answers=None, default=UNKNOWN):
        self.answers = {k: parse(v) if isinstance(v, str) else (YES if v else NO) for k, v in (answers or {}).items()}
        self.default = default
        self.asked = []

    async def ask(self, question, transcript):
        self.asked.append(question)
        return self.answers.get(question, self.default)


class ModelJudge:
    name = "model"

    def __init__(self, model):
        self.model = model

    async def ask(self, question, transcript):
        messages = [{"role": "system", "content": PROMPT},
                    {"role": "user", "content": f"Transcript:\n{transcript}\n\nQuestion: {question}"}]
        response = await self.model.complete(messages, [])
        if response.get("error"):
            return UNKNOWN
        return parse(response.get("content"))
