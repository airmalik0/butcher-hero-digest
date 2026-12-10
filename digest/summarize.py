"""Turns a card (one topic, one or many publications) into a short Russian summary with the AI."""

from __future__ import annotations

import re

from .ai import AIBadAnswer, AIClient, AIUnavailable
from .models import Item
from .textutil import clip, sha1

SYSTEM = """Ты редактор внутреннего дайджеста игровой студии Multicast Games. Игра: Butcher Hero (Hook'n'Chew RPG),
мобильная idle RPG. Тебе дают материалы сторонних авторов на одну тему. Пиши по-русски, коротко и по делу,
без воды и рекламных оборотов. Ничего не выдумывай: только то, что есть в материалах. Ссылайся на материалы
номерами [n]. Ответ — строго JSON-объект такого вида:
{
  "headline": "заголовок темы до 90 знаков, по-русски",
  "type": "одно из: новость, статья, обзор, гайд, ролик, обсуждение, баг-репорт, вопрос, мнение",
  "summary": "2–4 предложения: для статьи или ролика — пересказ главного; для обсуждения — о чём спорят",
  "debate": null или {"sides": [{"position": "позиция", "arguments": ["довод"], "refs": [n]}], "new": "что нового появилось в обсуждении или null"},
  "facts": [{"text": "проверяемый факт из материала: что показано, процитировано, указано в магазине или в посте студии", "refs": [n]}],
  "opinions": [{"text": "мнение или оценка игрока/автора", "refs": [n]}],
  "bugs": [{"text": "сообщение об ошибке или проблеме, как его описал игрок (не подтверждено)", "refs": [n]}],
  "added_by_author": null или "что сторонний автор добавил к посту студии: разбор, критика, новые данные",
  "key_refs": [n, ...]
}
Правила: слова игроков — это мнения или сообщения об ошибках, а не факты; «игрок сообщил, что…» в facts не клади.
facts — только то, что подтверждено не пересказом игрока: пост или патчноут студии, страница магазина, текст статьи
от редакции, то, что автор показывает в ролике. Номера [n] пиши только в refs, не в тексте. Если у материала только заголовок,
не додумывай содержание: напиши, что доступен только заголовок. debate заполняй, только если есть разные позиции.
Пустые списки допустимы."""


def build_prompt(items: list[Item], official: dict[str, Item], max_chars: int) -> str:
    per_item = max(300, max_chars // max(len(items), 1))
    lines = []
    for n, it in enumerate(items, 1):
        date = it.published_at.strftime("%Y-%m-%d") if it.published_at else "дата неизвестна"
        head = f"[{n}] {it.kind} | {it.platform} | {it.author or 'автор неизвестен'} | {date} | {it.url}"
        if it.is_thread_update:
            head += " | новое сообщение в старой ветке"
        lines.append(head)
        if it.title:
            lines.append(f"Заголовок: {it.title}")
        if it.only_title or not it.text.strip():
            lines.append("(доступен только заголовок)")
        else:
            lines.append(clip(it.text, per_item))
        if it.reacts_to and it.reacts_to in official:
            off = official[it.reacts_to]
            lines.append(f"Отвечает на пост студии ({off.url}): {clip(off.title + ' ' + off.text, 500)}")
        lines.append("")
    return "Материалы:\n\n" + "\n".join(lines)


def _refs(value, n_items: int) -> list[int]:
    out = []
    for r in value or []:
        try:
            r = int(r)
        except (TypeError, ValueError):
            continue
        if 1 <= r <= n_items and r not in out:
            out.append(r)
    return out


REF_IN_TEXT = re.compile(r"\s*\[\d+(?:\s*[,–-]\s*\d+)*\]")


def clean_text(text: str) -> str:
    """Models often repeat [n] inside the text although refs are separate; the page renders refs itself."""
    text = REF_IN_TEXT.sub("", str(text or "")).strip()
    return re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\.\s*\.$", ".", text))


def _points(value, n_items: int) -> list[dict]:
    out = []
    for p in value or []:
        if isinstance(p, str):
            p = {"text": p, "refs": []}
        if isinstance(p, dict) and str(p.get("text", "")).strip():
            out.append({"text": clean_text(p["text"]), "refs": _refs(p.get("refs"), n_items)})
    return out


def validate(answer: dict, n_items: int) -> dict:
    if not isinstance(answer, dict) or not str(answer.get("summary", "")).strip():
        raise AIBadAnswer("в ответе нет пересказа")
    debate = answer.get("debate")
    if isinstance(debate, dict) and debate.get("sides"):
        sides = []
        for s in debate.get("sides") or []:
            if isinstance(s, dict) and s.get("position"):
                sides.append(
                    {
                        "position": clean_text(s["position"]),
                        "arguments": [clean_text(a) for a in s.get("arguments") or [] if a],
                        "refs": _refs(s.get("refs"), n_items),
                    }
                )
        new = clean_text(debate.get("new") or "") or None
        debate = {"sides": sides, "new": new} if sides else None
    else:
        debate = None
    return {
        "headline": clip(str(answer.get("headline") or ""), 120),
        "type": str(answer.get("type") or "").strip().lower(),
        "summary": clean_text(answer["summary"]),
        "debate": debate,
        "facts": _points(answer.get("facts"), n_items),
        "opinions": _points(answer.get("opinions"), n_items),
        "bugs": _points(answer.get("bugs"), n_items),
        "added_by_author": (str(answer["added_by_author"]).strip() or None) if answer.get("added_by_author") else None,
        "key_refs": _refs(answer.get("key_refs"), n_items),
    }


def card_key(card_id: str, items: list[Item]) -> str:
    return f"{card_id}-{sha1(','.join(sorted(i.item_id for i in items)))[:10]}"


def summarize_card(
    client: AIClient, card_id: str, items: list[Item], official: dict[str, Item], max_chars: int
) -> dict:
    """Raises AIUnavailable (stop the AI for this run) or AIBadAnswer (skip this card)."""
    prompt = build_prompt(items, official, max_chars)
    key = card_key(card_id, items)
    try:
        result = validate(client.complete_json(SYSTEM, prompt, key), len(items))
    except AIBadAnswer:
        if client.s.replay:
            raise
        # free models sometimes break the JSON; one more attempt is cheaper than a card without a summary
        result = validate(client.complete_json(SYSTEM, prompt + "\n\nОтвет — только валидный JSON.", key), len(items))
    result["item_order"] = [i.item_id for i in items]
    result["model"] = client.last_model  # which link of the fallback chain wrote it, shown on the card
    return result


__all__ = ["AIBadAnswer", "AIUnavailable", "summarize_card", "card_key"]
