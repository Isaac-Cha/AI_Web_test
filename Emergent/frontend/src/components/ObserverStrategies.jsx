import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { observerRequest } from "@/context/ObserverSession";
import { useLang } from "@/context/LanguageContext";
import StrategyCarousel from "@/components/StrategyCarousel";

const rate = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 2 });
const money = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const percent = (value) => Number.isFinite(value) ? rate.format(value) : "—";
const tone = (value) => value > 0 ? "positive" : value < 0 ? "negative" : undefined;

export default function ObserverStrategies({ isApple = false, query = "", platform = "All", className = "" }) {
  const { lang } = useLang();
  const [entries, setEntries] = useState(null);
  const zh = lang === "zh";

  useEffect(() => {
    let active = true;
    observerRequest("/public/strategies").then((list) => {
      if (active) setEntries(list);
    }).catch(() => { if (active) setEntries([]); });
    return () => { active = false; };
  }, []);

  const name = zh ? "观摩策略" : "Observed strategies";
  const term = query.trim().toLowerCase();
  const filtered = (entries ?? []).filter((item) =>
    (platform === "All" || item.platform === platform) &&
    (!term || (item.label + " " + item.thesis).toLowerCase().includes(term)));
  const cards = filtered.map((item) => {
    const stats = item.statistics || {};
    const profit = Number.isFinite(stats.net_profit) ? [money.format(stats.net_profit), item.currency].filter(Boolean).join(" ") : "—";
    return {
      id: item.id,
      label: item.label,
      meta: [item.platform, item.account_type].filter(Boolean).join(" · "),
      description: item.thesis,
      score: item.score,
      curve: item.profit_curve_thumbnail ? "data:image/png;base64," + item.profit_curve_thumbnail : null,
      metrics: [
        { label: zh ? "累计净盈亏" : "Net profit", value: profit, tone: tone(stats.net_profit) },
        { label: zh ? "累计收益率" : "Total return", value: percent(stats.total_return), tone: tone(stats.total_return) },
        { label: zh ? "月均收益率" : "Average monthly return", value: percent(stats.month_return), tone: tone(stats.month_return) },
        { label: zh ? "最大净值回撤" : "Max equity drawdown", value: percent(stats.max_drawdown) },
      ],
      to: "/observer?account=" + item.id,
      testId: "observed-strategy-card",
    };
  });

  return <section className={"space-y-4 " + className} aria-label={name}>
    {cards.length
      ? <StrategyCarousel cards={cards} name={name} zh={zh} isApple={isApple} autoAdvanceMs={5000} />
      : entries && <p className={isApple ? "text-slate-600" : "text-slate-300"}>{zh ? "没有符合条件的观摩策略。" : "No observed strategies match."}</p>}
    <div className="flex justify-center pt-6">
      <Link to="/observer" className={"inline-flex min-h-11 min-w-52 items-center justify-center rounded-full border px-6 text-sm font-semibold transition-colors " +
        (isApple ? "border-blue-200 bg-blue-50 text-blue-800 hover:bg-blue-100" : "border-cyan-800 bg-slate-900 text-cyan-100 hover:border-cyan-400 hover:bg-slate-800")}>
        {zh ? "观摩列表" : "Observer Accounts"}
      </Link>
    </div>
  </section>;
}
