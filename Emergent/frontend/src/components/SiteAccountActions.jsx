import { useLang } from "@/context/LanguageContext";
import { ObserverUserControls } from "@/context/ObserverSession";

export default function SiteAccountActions({ isApple = false }) {
  const { t } = useLang();
  return <div className="flex shrink-0 flex-col items-stretch gap-1">
    <button
      type="button"
      data-testid="open-account-cta"
      onClick={() => window.dispatchEvent(new Event("open-wechat-panel"))}
      className={"min-h-6 whitespace-nowrap rounded-full px-3 text-xs font-semibold transition-colors " +
        (isApple ? "bg-[#0071E3] text-white hover:bg-blue-700" : "bg-gold text-black hover:bg-gold-300")}
    >
      {t.nav.openAccount}
    </button>
    <ObserverUserControls compact />
  </div>;
}
