import type { Me } from "../api/client";
import { usd } from "../format";

export function UsageMeter({ me }: { me: Me }) {
  const resets = new Date(me.resets_at).toLocaleDateString(undefined, {
    day: "numeric",
    month: "long",
    timeZone: "UTC",
  });
  return (
    <details className="usage">
      <summary aria-label="Usage this month">
        <meter min={0} max={me.budget_usd || 1} high={me.budget_usd * 0.8} value={me.spent_usd} />
        {usd(me.spent_usd)} of {usd(me.budget_usd)}
      </summary>
      <div className="usage-panel">
        <p>
          AI cost this month. It resets on {resets}, and new tasks stop at {usd(me.budget_usd)}.
        </p>
        {me.models.length > 0 && (
          <table>
            <thead>
              <tr>
                <th>Model</th>
                <th>Calls</th>
                <th>Tokens</th>
                <th>Cost</th>
              </tr>
            </thead>
            <tbody>
              {me.models.map((m) => (
                <tr key={m.model}>
                  <td>{m.model}</td>
                  <td>{m.calls}</td>
                  <td>{(m.input_tokens + m.output_tokens).toLocaleString()}</td>
                  <td>{usd(m.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </details>
  );
}
