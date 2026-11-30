# Crypto Council 🧠📊

Совет ИИ-аналитиков (Claude, ChatGPT, Gemini, DeepSeek, Llama) 2 раза в день анализирует крипторынок и присылает в Telegram торговый план: что брать, где вход/стоп/цели, на какой срок, почему, что стоит за монетой — и что НЕ трогать.

**Стоимость: 0 $.** Claude и ChatGPT работают через твои подписки (CLI), остальные — бесплатные API, данные — публичные.

## Как это работает
1. **Данные** (код, не ИИ): топ-150 CoinGecko, свечи 1d/4h Binance, funding и OI Hyperliquid, страх/жадность, TVL DefiLlama, новости 5 RSS.
2. **Скринер** отбирает кандидатов в 4 корзины: спот, свинг, фьючерсы, ранние альты.
3. **Раунд 1** — каждый ИИ независимо пишет мнение о рынке и идеи (Claude ещё и ищет в интернете).
4. **Раунд 2** — ИИ видят ответы друг друга, критикуют и правят свои идеи.
5. **Судья** (Claude Opus) сводит итоговый план.
6. **Риск-фильтр кода**: консенсус ≥2 ИИ, R:R ≥ 2, стоп обязателен и не шире лимита, расчёт размера позиции и плеча.
7. **Журнал**: каждый сигнал проверяется по реальным ценам → винрейт и средний R по каждому ИИ.

Настройки — в `config.yaml` (риск на сделку, плечо, модели, корзины).

---

## Запуск на GitHub (бесплатно, основной вариант)
Workflow `.github/workflows/daily.yml` сам запускает совет в 08:00 и 20:00 по Киеву, шлёт отчёт в Telegram, сохраняет его в `data/` и обновляет сайт на GitHub Pages.

1. Ключи кладутся в секреты репозитория (не в код). Из папки проекта:
   `gh secret set -f .env`
2. `CLAUDE_CODE_OAUTH_TOKEN` — из `claude setup-token` (подписка Claude, токен на год).
3. Ручной запуск: вкладка **Actions → daily → Run workflow** (галка «Только пересобрать сайт» — без ИИ).

## Сайт
`site/index.html` — дашборд: решение дня, графики TradingView (Lightweight Charts) с уровнями входа/стопа/целей, журнал сделок с точками входа и выхода, голосование ИИ, скринер. Свечи берутся вживую с Binance (иначе Hyperliquid, иначе снимок на момент отчёта).
Локально: `python -m src.site && python -m http.server -d site`.

## Локальный запуск
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env          # вписать ключи
.venv/bin/python -m src.main --no-llm    # только данные
.venv/bin/python -m src.main --dry-run   # полный прогон, отчёт в консоль
.venv/bin/python -m src.main             # с отправкой в Telegram
```
ChatGPT на подписке (опционально, только локально): `npm i -g @openai/codex && codex login`.

## Ключи (всё бесплатно)
| Что | Где взять |
|---|---|
| `TELEGRAM_BOT_TOKEN` | @BotFather → /newbot |
| `TELEGRAM_CHAT_ID` | напиши боту, затем открой `https://api.telegram.org/bot<TOKEN>/getUpdates` → `chat.id` |
| `CLAUDE_CODE_OAUTH_TOKEN` | `claude setup-token` (подписка Claude) |
| `GEMINI_API_KEY` | aistudio.google.com/apikey |
| `GITHUB_MODELS_TOKEN` | github.com/settings/tokens → fine-grained, право **Models: read** (GPT-4.1, если нет Codex) |
| `GROQ_API_KEY` | console.groq.com/keys |
| `OPENROUTER_API_KEY` | openrouter.ai/keys |
| `COINGECKO_API_KEY` | coingecko.com/en/api (демо, необязательно) |

Агенты без ключа просто пропускаются — можно начать с одного Claude + Gemini.

## Важно
Это аналитика ИИ, а не финансовый совет и не гарантия прибыли. Бот не торгует сам. Смотри на журнал точности, прежде чем увеличивать размер позиций.
