"""General conversation recovery, independent of the business domain."""
from ops_agent.agent_runtime import answered_question, dialogue_recovery_tier

def history(question, answer):
    return [{"prompt":"JACK • миссия #42\n"+question+
        "\n\nОтвет будет учтён в этой миссии. Запись требует отдельного согласования точного действия.",
        "owner_answer":answer}]

def test_answered_question_matches_across_domains():
    for question, answer in (("Какой турнир?", "#126"), ("Кто на смене?", "Артём"),
                             ("Какой склад?", "Бар"), ("Какую сумму проверить?", "5000")):
        assert answered_question(history(question,answer), "  "+question.upper()+"  ")
        assert not answered_question(history(question,answer), "Какие ещё данные нужны?")
        assert not answered_question(history(question,""),question)

def test_recovery_once_and_no_engineering():
    profiles={"fast":None,"standard":None,"reasoning":None,"deep":None,"engineering":None}
    assert dialogue_recovery_tier("fast",profiles,[])=="reasoning"
    assert dialogue_recovery_tier("reasoning",profiles,[])=="deep"
    assert dialogue_recovery_tier("deep",profiles,[]) is None
    assert dialogue_recovery_tier("standard",{"engineering":None},[]) is None
    assert dialogue_recovery_tier("fast",profiles,[{"dialogue_recovery":True}]) is None
