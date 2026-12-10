"""Evaluate an immutable server-calculated report when a user requests it."""

import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen


RUBRIC = "v2"
OPENAI_RESPONSES = "https://api.openai.com/v1/responses"
ARK_RESPONSES = "https://ark.cn-beijing.volces.com/api/v3/responses"
SEED_MODEL = "doubao-seed-2-0-lite-260428"
LIMITS = {"profitability": 45, "tail_risk": 35, "execution": 20}
METRICS = (
    "count", "trade_days", "profit", "factor", "win_rate", "payoff", "trade_loss",
    "balance_dd", "equity_dd", "position_streak", "batch_streak", "lot_min", "lot_max",
    "duration", "under_three_minutes_rate", "buy", "sell", "commission", "separate_fees",
)


def evidence(report):
    summary = report.get("summary") or {}
    if not summary.get("count"):
        raise ValueError("已有平仓交易后才能评估")
    values = {key: summary[key] for key in METRICS if summary.get(key) is not None}
    values.update({key: value for key, value in report.get("list_statistics", {}).items()
                   if key in ("day_return", "week_return", "month_return", "annual_return", "total_return")})
    periods = [row for row in report.get("periods", []) if row.get("profit") is not None]
    if periods:
        values["daily_profit_extremes"] = sorted(
            [{"date": row["date"], "profit": row["profit"]} for row in periods],
            key=lambda row: row["profit"],
        )
        days = values["daily_profit_extremes"]
        values["daily_profit_extremes"] = days[:3] + days[max(3, len(days) - 3):]
    if report.get("position_profile"):
        values["position_profile"] = report["position_profile"]
    rules = report.get("evidence") or {}
    values["position_features"] = {key: rules[key] for key in ("layers", "adverse", "increased") if key in rules}
    if examples := rules.get("examples"):
        values["adverse_add_examples"] = [
            {key: row[key] for key in ("symbol", "price_change", "multiple")} for row in examples[:8]
        ]
    risk = report.get("risk") or {}
    risks = [row for row in risk.get("days", []) if row.get("batch")]
    values["quote_coverage"] = dict(priced_days=len(risks), report_days=len(risk.get("days", [])))
    if risks:
        values["largest_observed_floating_loss"] = max(row["batch"]["value"] for row in risks)
    return values


def schema(evidence_keys):
    string = {"type": "string"}
    references = {"type": "array", "items": {"type": "string", "enum": sorted(evidence_keys)}}
    scores = {"type": "object", "properties": {
        key: {"anyOf": [{"type": "integer"}, {"type": "null"}]} for key in LIMITS
    }, "required": list(LIMITS), "additionalProperties": False}
    properties = dict(scores=scores, thesis=string, strengths=string, weaknesses=string,
                      conclusion=string, coverage=string, references=references)
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def validate(result, data):
    for key, maximum in LIMITS.items():
        value = result["scores"][key]
        if value is not None and (type(value) is not int or not 0 <= value <= maximum):
            raise ValueError("模型评分超出分项范围")
    if not result["references"] or any(key not in data for key in result["references"]):
        raise ValueError("模型评估引用了未知证据")
    for name in ("thesis", "strengths", "weaknesses", "conclusion", "coverage"):
        if not isinstance(result[name], str) or not 0 < len(result[name].strip()) <= 3000:
            raise ValueError("模型评估内容不完整")
    scores = list(result["scores"].values())
    result["score"] = sum(scores) if all(score is not None for score in scores) else None
    return result


class EvaluationProviderError(RuntimeError):
    def __init__(self, error):
        self.status_code = error.code
        try:
            with error:
                code = (json.loads(error.read(8192)).get("error") or {}).get("code")
        except (ValueError, AttributeError):
            code = None
        self.provider_code = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,79}", code) else None
        super().__init__(f"HTTP {self.status_code}" + (f" {self.provider_code}" if self.provider_code else ""))


def evaluate(data, api_key, model, endpoint=OPENAI_RESPONSES):
    prompt = (
        "用中文评价一份历史观摩账号报告。references 至少填写一个实际使用的输入 JSON 一级字段名。"
        "逐字使用原字段名，不填写中文名称、字段值、子字段或路径。"
        "盈利表现满分45、尾部风险35、规则与执行20。"
        "数据覆盖独立说明，不占分，不扣分。关键证据不足时对应评分返回null。"
        "区分观察到的行为和对策略逻辑的推断，覆盖不足时勿推断真实最大浮亏。"
        "给出策略原理、优缺点、执行条件和结论，勿补造数值。"
    )
    payload = dict(model=model, instructions=prompt, input=json.dumps(data, ensure_ascii=False),
                   text={"format": {"type": "json_schema", "name": "observer_review", "strict": True, "schema": schema(data)}},
                   store=False, max_output_tokens=2800)
    if endpoint == ARK_RESPONSES:
        payload["thinking"] = {"type": "disabled"}
    request = Request(endpoint, data=json.dumps(payload).encode(),
                      headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=60) as response:
            answer = json.load(response)
    except HTTPError as error:
        raise EvaluationProviderError(error) from None
    if answer.get("status") != "completed":
        raise ValueError("模型未完成评估")
    output = [part["text"] for item in answer.get("output", []) for part in item.get("content", [])
              if part.get("type") == "output_text"]
    return validate(json.loads("".join(output)), data)


def settings():
    if seed_key := os.getenv("OBSERVER_SEED_API_KEY", "").strip():
        model = os.getenv("OBSERVER_SEED_MODEL", "").strip() or SEED_MODEL
        return seed_key, model, ARK_RESPONSES
    return os.getenv("OPENAI_API_KEY", "").strip(), os.getenv("OBSERVER_OPENAI_MODEL", "").strip(), OPENAI_RESPONSES
