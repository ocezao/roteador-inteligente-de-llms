# Roteador inteligente de LLMs

API FastAPI para aplicações que precisam lidar com provedores indisponíveis, lentos ou sob limite de requisições. O cliente envia uma conversa em formato compatível com Chat Completions. O roteador tenta os provedores configurados em ordem de prioridade e guarda respostas bem-sucedidas em cache.

## Arquitetura e decisões

```mermaid
flowchart LR
    A[Cliente] --> B[FastAPI]
    B --> C{Cache em memória ou SQLite}
    C -->|Acerto| D[Resposta]
    C -->|Falta| E[Seleção por prioridade]
    E --> F[HTTPX]
    F -->|Sucesso| G[Registrar métricas e armazenar]
    G --> D
    F -->|Falha| H{Outro provedor disponível?}
    H -->|Sim| E
    H -->|Não| I[HTTP 503]
```

- `app/router.py` tenta Groq, Gemini, NVIDIA, DeepSeek e OpenRouter, nessa ordem. Com `model=auto`, cada um usa o modelo padrão configurado no código.
- O cache L1 usa memória e o L2 usa SQLite em modo WAL. A chave SHA-256 abrange o JSON completo, com ordenação estável das chaves. Parâmetros de geração diferentes passam a produzir entradas distintas.
- Esta adaptação registra por provedor tentativas, sucessos, taxa de sucesso e latência média em milissegundos. A média inclui tentativas com falha. A consulta `GET /health` distingue provedores com chave e fora de espera. Estatísticas reiniciam com o processo.
- Em HTTP 429 e 5xx, o roteador usa `Retry-After` em segundos, limitado a uma hora, com padrão de 60 segundos. Falhas de transporte e respostas sem escolhas válidas dão lugar à próxima opção. Se as tentativas se esgotarem, a API devolve 503 e mantém o cache livre de respostas simuladas.

## Executar

Com Python 3.12 em um terminal POSIX, a partir de uma pasta vazia:

```sh
git clone https://github.com/ocezao/roteador-inteligente-de-llms.git
cd roteador-inteligente-de-llms
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt pytest
cp .env.example .env
python -m pytest -q
python run.py
```

Preencha apenas as chaves dos provedores autorizados em `.env`. As opções são `GROQ_API_KEY`, `GEMINI_API_KEY`, `NVIDIA_API_KEY`, `DEEPSEEK_API_KEY` e `OPENROUTER_API_KEY`. Sem chaves, a rota de geração retorna 503 em uma consulta fora do cache. Para usar o contêiner, execute `docker compose up --build` no lugar do processo local.

## Exemplo de uso

```sh
curl -s http://127.0.0.1:8000/health
curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"auto","messages":[{"role":"user","content":"Quanto é 2 + 2?"}]}'
curl -s http://127.0.0.1:8000/v1/cache/stats
```

Em uma resposta nova, `_router_metadata.attempts` registra a ordem e a duração das tentativas. Ao repetir a requisição dentro do TTL padrão de uma hora, consulte `cached` e `cache_lookup_latency_ms`. A comparação é operacional. A API não calcula preços ou economias estimadas.

## Validação e limites

Passaram 11 testes com pytest e a compilação dos módulos Python. A suíte usa HTTP simulado e SQLite temporário para testar 429, 502, timeout, resposta inválida, indisponibilidade total, separação de parâmetros, persistência e expiração. As chamadas comerciais e a execução local do Docker ficaram fora desse teste.

Use em ambiente individual de confiança. A API local não autentica usuários. O SQLite armazena respostas em texto e compartilha o cache entre chamadas do processo. O fallback pode transmitir a conversa a vários operadores, com modelos, preços e políticas distintas. A rota aceita respostas sem streaming e a seleção segue prioridade fixa.

## Origem, licença e manutenção

Adaptação independente de [m4stanuj/mast-llm-router](https://github.com/m4stanuj/mast-llm-router), a partir do [commit 90b85e0](https://github.com/m4stanuj/mast-llm-router/commit/90b85e0c7121a430f56a74b2f1ac546b79010332). O histórico da branch de origem e o aviso de copyright de Mast Anuj (m4stanuj) estão preservados. Distribuição sob a [licença MIT](LICENSE). Ao redistribuir cópias ou partes substanciais, inclua o aviso de copyright e o texto da licença.

**Mantenedor da adaptação** — Cesar Augusto Machado · [GitHub](https://github.com/ocezao) · [LinkedIn](https://www.linkedin.com/in/cesarmachadoia/)

Desenvolvimento assistido por IA. As mudanças desta versão estão descritas acima e registradas nos commits posteriores à base original.
