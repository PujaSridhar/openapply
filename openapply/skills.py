"""A compact skills vocabulary used to compare a resume with a job description.

Each canonical skill maps to the spellings people actually write. Matching is
whole-word and case-insensitive, so "Go" the language needs care (see GO_RE).
Add your own in config: search.extra_skills: {"Temporal": ["temporal.io", "temporal"]}
"""

from __future__ import annotations

import re
from functools import lru_cache

SKILLS: dict[str, list[str]] = {
    # languages
    "Python": ["python"],
    "Java": ["java"],
    "JavaScript": ["javascript", "js", "node.js", "nodejs"],
    "TypeScript": ["typescript"],
    "C": ["c language", "c programming", "c/c++"],
    "C++": ["c++", "cpp"],
    "C#": ["c#", ".net", "dotnet"],
    "Go": ["golang"],
    "Rust": ["rust"],
    "Scala": ["scala"],
    "Kotlin": ["kotlin"],
    "Swift": ["swift"],
    "Ruby": ["ruby", "rails", "ruby on rails"],
    "PHP": ["php"],
    "R": ["r language", "rstudio"],
    "SQL": ["sql"],
    "Bash": ["bash", "shell scripting", "shell"],
    # web and backend
    "React": ["react", "react.js", "reactjs"],
    "Next.js": ["next.js", "nextjs"],
    "Vue": ["vue", "vue.js"],
    "Angular": ["angular"],
    "HTML/CSS": ["html", "css", "tailwind"],
    "FastAPI": ["fastapi"],
    "Django": ["django"],
    "Flask": ["flask"],
    "Spring Boot": ["spring boot", "spring framework"],
    "REST APIs": ["restful", "rest api", "rest apis", "restful apis"],
    "GraphQL": ["graphql"],
    "gRPC": ["grpc"],
    "Microservices": ["microservices", "microservice"],
    # data
    "PostgreSQL": ["postgresql", "postgres"],
    "MySQL": ["mysql"],
    "MongoDB": ["mongodb", "mongo"],
    "Redis": ["redis"],
    "DuckDB": ["duckdb"],
    "Snowflake": ["snowflake"],
    "BigQuery": ["bigquery"],
    "Databricks": ["databricks"],
    "Spark": ["spark", "pyspark", "apache spark"],
    "Kafka": ["kafka"],
    "Airflow": ["airflow"],
    "dbt": ["dbt"],
    "ETL": ["etl", "elt", "data pipelines", "data pipeline"],
    "Data Warehousing": ["data warehouse", "data warehousing", "data modeling", "data modelling"],
    "Pandas": ["pandas"],
    "NumPy": ["numpy"],
    "Tableau": ["tableau"],
    "Power BI": ["power bi", "powerbi"],
    # ML / AI
    "Machine Learning": ["machine learning", "ml"],
    "Deep Learning": ["deep learning"],
    "PyTorch": ["pytorch", "torch"],
    "TensorFlow": ["tensorflow", "keras"],
    "Scikit-learn": ["scikit-learn", "sklearn", "scikit learn"],
    "XGBoost": ["xgboost", "lightgbm"],
    "Hugging Face": ["hugging face", "huggingface", "transformers library"],
    "Transformers": ["transformers", "transformer models"],
    "LLMs": ["llm", "llms", "large language model", "large language models", "genai", "generative ai", "gen ai"],
    "RAG": ["rag", "retrieval augmented generation", "retrieval-augmented generation"],
    "AI Agents": ["agentic", "ai agents", "llm agents", "multi-agent", "agent frameworks", "tool use", "function calling"],
    "Prompt Engineering": ["prompt engineering", "prompting"],
    "Fine-tuning": ["fine-tuning", "fine tuning", "finetuning", "lora", "qlora", "peft", "rlhf", "sft"],
    "LLM Evaluation": ["evals", "llm evaluation", "model evaluation", "evaluation frameworks"],
    "LangChain": ["langchain", "langgraph"],
    "LlamaIndex": ["llamaindex", "llama index"],
    "OpenAI API": ["openai api", "openai", "gpt-4", "gpt-4o"],
    "Vector Databases": ["vector database", "vector databases", "vector db", "pinecone", "weaviate", "qdrant",
                         "milvus", "chroma", "pgvector", "faiss"],
    "Embeddings": ["embeddings", "embedding models", "semantic search"],
    "NLP": ["nlp", "natural language processing"],
    "Computer Vision": ["computer vision", "image processing", "opencv"],
    "Reinforcement Learning": ["reinforcement learning"],
    "MLOps": ["mlops", "ml ops", "model deployment", "model serving", "mlflow", "kubeflow"],
    "vLLM": ["vllm", "tensorrt", "triton inference"],
    "CUDA": ["cuda", "gpu programming"],
    "Distributed Training": ["distributed training", "ddp", "fsdp", "deepspeed", "multi-gpu", "slurm"],
    "Statistics": ["statistics", "statistical modeling", "hypothesis testing"],
    "A/B Testing": ["a/b testing", "ab testing", "experimentation"],
    "Forecasting": ["forecasting", "time series"],
    "Knowledge Graphs": ["knowledge graph", "knowledge graphs", "neo4j"],
    "Robotics": ["robotics", "ros", "ros2"],
    # cloud and infra
    "AWS": ["aws", "amazon web services", "lambda", "s3", "ec2", "sagemaker"],
    "GCP": ["gcp", "google cloud", "vertex ai"],
    "Azure": ["azure"],
    "Docker": ["docker", "containers", "containerization"],
    "Kubernetes": ["kubernetes", "k8s", "eks", "gke"],
    "Terraform": ["terraform", "infrastructure as code"],
    "CI/CD": ["ci/cd", "cicd", "github actions", "jenkins", "continuous integration"],
    "Linux": ["linux", "unix"],
    "Git": ["git", "github"],
    "Observability": ["observability", "monitoring", "prometheus", "grafana", "datadog", "opentelemetry"],
    "System Design": ["system design", "distributed systems", "scalable systems"],
    "Data Structures & Algorithms": ["data structures", "algorithms", "dsa"],
}

# "Go" is also an English word; only count it when it plainly means the language.
GO_RE = re.compile(r"\b(golang|go\s*\(lang\)|go,\s*(python|java|rust)|(python|java|rust),\s*go\b|in\s+go\b)", re.I)


@lru_cache(maxsize=8)
def _compiled(extra_items: tuple = ()) -> list[tuple[str, re.Pattern]]:
    table = dict(SKILLS)
    for name, aliases in extra_items:
        table[name] = list(aliases)
    out = []
    for canon, aliases in table.items():
        alts = sorted({a.lower() for a in aliases} | {canon.lower()}, key=len, reverse=True)
        pattern = "|".join(re.escape(a) for a in alts)
        # word-ish boundaries that also work for c++, c#, .net, ci/cd
        out.append((canon, re.compile(rf"(?<![a-z0-9]){'(?:' + pattern + ')'}(?![a-z0-9])", re.I)))
    return out


def extract_skills(text: str, extra: dict[str, list[str]] | None = None) -> set[str]:
    """Return canonical skill names that appear in text."""
    text = text or ""
    extra_items = tuple(sorted((k, tuple(v)) for k, v in (extra or {}).items()))
    found = set()
    for canon, rx in _compiled(extra_items):
        if canon == "Go":
            if GO_RE.search(text):
                found.add(canon)
        elif canon == "R":
            if re.search(r"(?<![a-z0-9])(r language|rstudio|r,\s*python|python,\s*r)(?![a-z0-9])", text, re.I):
                found.add(canon)
        elif canon == "C":
            if re.search(r"(?<![a-z0-9#+])(c language|c programming|c/c\+\+|languages?:?[^\n]{0,40}\bc\b(?![+#]))", text, re.I):
                found.add(canon)
        elif rx.search(text):
            found.add(canon)
    return found


def skill_weights(description: str, skills: set[str]) -> dict[str, float]:
    """Weight each skill a job asks for by where and how often it appears.

    Skills in a 'requirements' / 'what you'll need' section count more than ones
    under 'nice to have' / 'bonus'.
    """
    text = description or ""
    lower = text.lower()
    nice_start = None
    for marker in ("nice to have", "nice-to-have", "bonus", "preferred qualifications", "pluses", "plus if",
                   "good to have", "would be a plus"):
        i = lower.find(marker)
        if i != -1 and (nice_start is None or i < nice_start):
            nice_start = i
    weights = {}
    table = dict(_compiled())
    for skill in skills:
        rx = table.get(skill)
        positions = [m.start() for m in rx.finditer(text)] if rx else []
        if not positions:
            weights[skill] = 1.0
            continue
        required = [p for p in positions if nice_start is None or p < nice_start]
        base = 1.0 if required else 0.5
        weights[skill] = base + min(len(positions) - 1, 3) * 0.15
    return weights
