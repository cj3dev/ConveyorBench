import { useState } from 'react';
import { STR, type Story } from '../../story';
import { IconCheck, IconCross } from '../Icons';

/** Keep the three headline numbers in place when revealing the rest of the shift. */
export function ScoreStrip({ story }: { story: Story }) {
  const [expanded, setExpanded] = useState(false);
  const goals = expanded
    ? [...story.strip, ...story.goals.filter((g) => !story.strip.some((s) => s.id === g.id))]
    : story.strip;
  return (
    <section className="s-score" data-testid="score-strip" aria-labelledby="shift-results">
      <header>
        <h2 id="shift-results">{STR.shiftResults}</h2>
        <button
          type="button"
          className="s-more"
          data-testid="toggle-goals"
          aria-expanded={expanded}
          aria-controls="shift-goals"
          onClick={() => setExpanded((open) => !open)}
        >
          {expanded ? STR.highlights : STR.allGoals}
          <svg
            width="12"
            height="12"
            viewBox="0 0 12 12"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="m2 4 4 4 4-4" />
          </svg>
        </button>
      </header>
      <div id="shift-goals" className="s-goals">
        {goals.map((g) => (
          <div
            key={g.id}
            className={`s-box ${g.met ? 'ok' : 'bad'}`}
            data-testid={`score-${g.id}`}
            data-met={g.met}
            data-goal={g.id}
            title={g.label}
          >
            <b>{g.value}</b>
            <span>
              {g.short}
              <small>{STR.goalLine(g.goal)}</small>
            </span>
            <div className="s-outcome" role="img" aria-label={g.met ? 'Goal met' : 'Goal missed'}>
              {g.met ? <IconCheck /> : <IconCross />}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
