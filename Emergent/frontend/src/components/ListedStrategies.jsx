import StrategyCarousel from "@/components/StrategyCarousel";
import { useLang } from "@/context/LanguageContext";
import { useHref } from "@/components/VersionSwitcher";

// 已从 EA 策略模块下架的条目（金龙13号原先是独立上架的 EA）
export const HIDDEN_EA_IDS = ["ea-golden-dragon-13"];

export default function ListedStrategies({ entries, isApple = false, testPrefix = "ea-card-" }) {
  const { lang, t } = useLang();
  const href = useHref();
  const zh = lang === "zh";
  const cards = entries.filter((ea) => !HIDDEN_EA_IDS.includes(ea.id)).map((ea) => ({
    id: ea.id,
    label: (zh ? ea.name_zh : ea.name_en) || ea.name_zh || ea.name_en,
    meta: [ea.symbol, ea.platform].filter(Boolean).join(" · "),
    description: (zh ? ea.strategy_zh : ea.strategy_en) || ea.strategy_zh,
    cover: ea.cover,
    note: zh ? ea.cooperation_zh : ea.cooperation_en,
    metrics: [
      { label: t.ea.col.profit, value: ea.profit_monthly || "—" },
      { label: t.ea.col.dd, value: ea.max_drawdown || "—" },
      { label: t.ea.col.risk, value: ea.risk_level || "—" },
      { label: t.ea.col.min, value: ea.min_capital || "—" },
    ],
    to: href("/ea/" + ea.id),
    testId: testPrefix + ea.id,
    linkTestId: "ea-detail-" + ea.id,
  }));
  return <StrategyCarousel cards={cards} name={zh ? "已上架 EA 策略" : "Listed EA strategies"} zh={zh} isApple={isApple} />;
}
