import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import "./StrategyCarousel.css";

function distanceFrom(index, active, count) {
  const offset = (index - active + count) % count;
  return offset > count / 2 ? offset - count : offset;
}

function StrategyCard({ card, active, zh }) {
  return <>
    {card.cover && <img className="strategy-card__cover" src={card.cover} alt="" loading="lazy" />}
    <div className="strategy-card__body">
      <div className="strategy-card__top">
        <div className="strategy-card__meta">{card.meta}</div>
        {card.score != null && <div className="strategy-card__score">
          <span>{zh ? "评分" : "Score"}</span><strong>{card.score}</strong>
        </div>}
      </div>
      <h3>{card.label}</h3>
      <p className="strategy-card__description">{card.description}</p>
      {card.curve && <div className="strategy-card__curve">
        <span>{zh ? "累计已实现盈亏" : "Realized P&L"}</span>
        <img src={card.curve} alt={zh ? "累计收益曲线" : "Cumulative return curve"} loading={active ? "eager" : "lazy"} />
      </div>}
      <dl className="strategy-card__metrics">
        {card.metrics.map(({ label, value, tone }) => <div key={label}>
          <dt>{label}</dt><dd data-tone={tone}>{value}</dd>
        </div>)}
      </dl>
      {card.note && <p className="strategy-card__note">{card.note}</p>}
    </div>
  </>;
}

export default function StrategyCarousel({ cards, name, zh, isApple = false, autoAdvanceMs = 0 }) {
  const [selected, setSelected] = useState(null);
  const [hovered, setHovered] = useState(false);
  const [keyboardFocus, setKeyboardFocus] = useState(false);
  const stage = useRef(null);
  const gesture = useRef(null);
  const suppressClick = useRef(false);
  const count = cards.length;
  const active = Math.max(0, cards.findIndex(({ id }) => id === selected));
  const nextId = count > 1 ? cards[(active + 1) % count].id : null;

  useEffect(() => {
    if (!autoAdvanceMs || count < 2 || hovered || keyboardFocus) return;
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const timer = window.setInterval(() => {
      if (!document.hidden && !gesture.current && !reducedMotion.matches) setSelected(nextId);
    }, autoAdvanceMs);
    return () => window.clearInterval(timer);
  }, [autoAdvanceMs, count, hovered, keyboardFocus, nextId]);

  if (!count) return null;

  const show = (index) => setSelected(cards[(index + count) % count].id);
  const label = (text, id) => zh ? text + id : "Show " + id;

  function moveByKey(event) {
    if (event.altKey || event.ctrlKey || event.metaKey || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    if (stage.current?.contains(event.target)) stage.current.focus({ preventScroll: true });
    if (event.key === "Home") show(0);
    else if (event.key === "End") show(count - 1);
    else show(active + (event.key === "ArrowLeft" ? -1 : 1));
  }

  function startSwipe(event) {
    suppressClick.current = false;
    if (event.pointerType !== "mouse" && count > 1) {
      gesture.current = { id: event.pointerId, x: event.clientX, y: event.clientY };
    }
  }

  function finishSwipe(event) {
    const start = gesture.current;
    gesture.current = null;
    if (!start || start.id !== event.pointerId) return;
    const x = event.clientX - start.x;
    const y = event.clientY - start.y;
    if (Math.abs(x) < 38 || Math.abs(x) <= Math.abs(y)) return;
    suppressClick.current = true;
    show(active + (x < 0 ? 1 : -1));
  }

  return <div className="strategy-carousel" data-theme={isApple ? "light" : "dark"} role="region"
    aria-label={name} aria-roledescription={zh ? "轮播" : "carousel"} onKeyDown={count > 1 ? moveByKey : undefined}
    onPointerEnter={autoAdvanceMs ? (event) => { if (event.pointerType === "mouse") setHovered(true); } : undefined}
    onPointerLeave={autoAdvanceMs ? () => setHovered(false) : undefined}
    onFocusCapture={autoAdvanceMs ? (event) => setKeyboardFocus(event.target.matches(":focus-visible")) : undefined}
    onBlurCapture={autoAdvanceMs ? (event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) setKeyboardFocus(false);
    } : undefined}>
    <div className="strategy-carousel__viewport" onPointerDown={startSwipe} onPointerUp={finishSwipe}
      onPointerCancel={() => { gesture.current = null; }} onClickCapture={(event) => {
        if (!suppressClick.current || event.detail === 0) return;
        suppressClick.current = false;
        event.preventDefault();
        event.stopPropagation();
      }}>
      <div className="strategy-carousel__stage" ref={stage} tabIndex={count > 1 ? 0 : undefined}
        aria-label={zh ? "使用方向键切换策略" : "Use the arrow keys to browse strategies"}>
        {cards.map((card, index) => {
          const offset = distanceFrom(index, active, count);
          const depth = Math.abs(offset);
          const slot = Math.max(-3, Math.min(3, offset));
          return <div key={card.id} className="strategy-carousel__slot" data-slot={slot} data-depth={Math.min(depth, 3)}>
            <article className="strategy-card" aria-hidden={offset !== 0 || undefined}
              aria-label={offset === 0 ? card.label : undefined} data-testid={card.testId}>
              <StrategyCard card={card} active={!offset} zh={zh} />
              {offset === 0 && <Link className="strategy-card__link" to={card.to} data-testid={card.linkTestId}
                aria-label={zh ? `查看${card.label}详情` : `View details for ${card.label}`} />}
            </article>
            {depth === 1 && <button className="strategy-carousel__neighbor" type="button" tabIndex={-1}
              aria-label={label("切换到", card.label)} onClick={() => {
                show(index);
                stage.current?.focus({ preventScroll: true });
              }} />}
          </div>;
        })}
      </div>
    </div>
    {count > 1 && <div className="strategy-carousel__selection">
      <span aria-live={autoAdvanceMs && !keyboardFocus && !hovered ? "off" : "polite"} className="sr-only">{(active + 1) + " / " + count + " · " + cards[active].label}</span>
      <div className="strategy-carousel__dots" role="group" aria-label={zh ? "选择策略" : "Select a strategy"}>
        {cards.map(({ id, label: name }, index) => <button key={id} type="button" onClick={() => show(index)}
          aria-label={label("切换到", name)} aria-current={index === active ? "true" : undefined} />)}
      </div>
      <span aria-hidden="true" className="strategy-carousel__position">
        {String(active + 1).padStart(2, "0")} <span>/</span> {String(count).padStart(2, "0")}
      </span>
    </div>}
  </div>;
}
