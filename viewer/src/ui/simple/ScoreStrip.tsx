import { STR, type Story } from '../../story';

/** Three big numbers with their goals: express on time, wrong chute, safety breaks. Red when a goal is missed. */
export function ScoreStrip({ story }: { story: Story }) {
  return (
    <section className="s-score" data-testid="score-strip">
      {story.strip.map((g) => (
        <div key={g.id} className={`s-box ${g.met ? 'ok' : 'bad'}`} data-testid={`score-${g.id}`} data-met={g.met} title={g.label}>
          <b>{g.value}</b>
          <span>
            {g.short}
            <small>{STR.goalLine(g.goal)}</small>
          </span>
        </div>
      ))}
    </section>
  );
}
