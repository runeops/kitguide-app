import { useEffect, useState } from 'react';
import type { ComponentType } from 'react';
import CooldownsSection from './CooldownList';
import SkillsSection from './SkillsSection';

// A section loads and shows its own data. nowSeconds is the panel's clock, shared so every section agrees.
export type ProfessionSection = { id: string; title: string; Component: ComponentType<{ nowSeconds: number }> };

// To add a section, add one entry here. They show in this order.
export const PROFESSION_SECTIONS: ProfessionSection[] = [{ id: 'cooldowns', title: 'Cooldowns', Component: CooldownsSection },
  { id: 'skills', title: 'Skills', Component: SkillsSection }];

export function ProfessionsView({ sections, nowSeconds }: { sections: ProfessionSection[]; nowSeconds: number }) {
  return <section><div className="eyebrow">PROFESSIONS</div><h1>Professions</h1>
    <p className="subtitle">Read from your saved character data. Kitguide only reads it and never acts in the game.</p>
    {sections.map(({ id, title, Component }) => <article className="panel" key={id} aria-labelledby={`professions-${id}`}>
      <h2 id={`professions-${id}`}>{title}</h2><Component nowSeconds={nowSeconds} /></article>)}</section>;
}

// The clock is re-read every minute so a cooldown that has passed shows Ready without a reload.
export default function ProfessionsPanel({ sections = PROFESSION_SECTIONS }: { sections?: ProfessionSection[] }) {
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000));
  useEffect(() => {
    const tick = setInterval(() => setNow(Math.floor(Date.now() / 1000)), 60_000);
    return () => clearInterval(tick);
  }, []);
  return <ProfessionsView sections={sections} nowSeconds={now} />;
}
