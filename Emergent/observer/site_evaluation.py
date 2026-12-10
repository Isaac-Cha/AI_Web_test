"""Evaluate an immutable server-calculated report when a user requests it."""

import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from reports import balance_drawdown


RUBRIC = "v3"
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
        worst_day = days[0]
        values["max_daily_realized_loss"] = dict(
            amount=max(0, -worst_day["profit"]), date=worst_day["date"] if worst_day["profit"] < 0 else None
        )
        values["daily_profit_extremes"] = days[:3] + days[max(3, len(days) - 3):]
    if curve := report.get("profit_curve"):
        initial = summary.get("initial")
        basis = initial if initial is not None and initial > 0 else 0
        drawdown = balance_drawdown((stamp, pnl + basis) for stamp, pnl in curve)
        values["realized_drawdown"] = dict(amount=drawdown["amount"], times=drawdown["amount_times"])
        if basis and drawdown["percent"] is not None:
            values["realized_drawdown"]["percent"] = drawdown["percent"]
    if report.get("position_profile"):
        values["position_profile"] = report["position_profile"]
    rules = report.get("evidence") or {}
    values["position_features"] = {key: rules[key] for key in ("layers", "adverse", "increased") if key in rules}
    if examples := rules.get("examples"):
        values["adverse_add_examples"] = [
            {key: row[key] for key in ("symbol", "price_change", "multiple")} for row in examples[:8]
        ]
    risk_days = (report.get("risk") or {}).get("days", [])
    risks = [row for row in risk_days if row.get("batch")]
    covered = sum(row.get("quote_coverage") is True or row.get("status") == "已由日价上界核实" for row in risks)
    values["quote_coverage"] = dict(priced_days=len(risks), covered_days=covered, report_days=len(risk_days))
    if risks:
        values["largest_observed_floating_loss"] = max(row["batch"]["value"] for row in risks)
    return values


def schema(evidence_keys):
    string = {"type": "string"}
    references = {"type": "array", "items": {"type": "string", "enum": sorted(evidence_keys)}}
    scores = {"type": "object", "properties": {
        key: {"type": "integer"} for key in LIMITS
    }, "required": list(LIMITS), "additionalProperties": False}
    properties = dict(scores=scores, thesis=string, strengths=string, weaknesses=string,
                      conclusion=string, coverage=string, references=references)
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def validate(result, data):
    scores = result["scores"]
    if scores.keys() != LIMITS.keys():
        raise ValueError("模型评分分项不完整")
    for key, maximum in LIMITS.items():
        value = scores[key]
        if type(value) is not int or not 0 <= value <= maximum:
            raise ValueError("模型评分超出分项范围")
    if not result["references"] or any(key not in data for key in result["references"]):
        raise ValueError("模型评估引用了未知证据")
    for name in ("thesis", "strengths", "weaknesses", "conclusion", "coverage"):
        if not isinstance(result[name], str) or not 0 < len(result[name].strip()) <= 3000:
            raise ValueError("模型评估内容不完整")
    result["score"] = sum(scores.values())
    if "largest_observed_floating_loss" not in data:
        result["coverage"] = "最大浮亏缺失。风险分依据已实现交易数据。\n" + result["coverage"]
    elif data["quote_coverage"]["covered_days"] < data["quote_coverage"]["report_days"]:
        result["coverage"] = "最大浮亏仅代表已有报价覆盖范围，完整历史最大浮亏未核实。\n" + result["coverage"]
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
        "必须给出三个整数分项，盈利表现0至45、尾部风险0至35、规则与执行0至20。"
        "尾部风险依据 realized_drawdown（日终累计已实现收益从高点的最大回落，排除出入金）、"
        "max_daily_realized_loss（最差平仓日净亏损金额）、position_streak 和 batch_streak（完整仓位和批次连亏）。"
        "缺少历史浮亏时仍使用可用的已实现交易证据给风险分。有浮亏估值时结合其覆盖范围补充判断。"
        "数据覆盖单列，不占分，不因缺报价扣分。禁止把平仓数据或部分报价估值写成完整历史最大浮亏。"
        "区分观察到的行为和对策略逻辑的推断。"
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
