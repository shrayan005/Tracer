import { Plug } from "lucide-react";
import { useState } from "react";
import { useConnectedApps, useDisconnectApp } from "../api/queries";
import type { ConnectedApp } from "../api/types";
import { ErrorNotice } from "../components/ErrorNotice";
import { SkeletonRows } from "../components/Skeleton";
import { PageHeader } from "../layout/PageHeader";
import { relativeDate } from "../lib/format";

const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

/** The MCP clients (Claude Code, claude.ai, ChatGPT...) that logged in to your account through OAuth and can still
 *  act as you, with a Disconnect button each: the web version of `python -m app.cli oauth list / revoke`. */
export function ConnectedAppsPage() {
  const apps = useConnectedApps();
  const disconnect = useDisconnectApp();
  const [pending, setPending] = useState<string | null>(null);

  const onDisconnect = (app: ConnectedApp) => {
    const name = app.name ?? "this app";
    if (!window.confirm(`Disconnect “${name}”? It stops working at once; to use it again, connect it again and click Allow.`)) return;
    setPending(app.client_id);
    disconnect.mutate(app.client_id, { onSettled: () => setPending(null) });
  };

  return (
    <>
      <PageHeader title="Connected apps" />
      <div className="main-body">
        <div className="column column-wide">
          <p className="muted">
            Apps that use Tracer through MCP after you clicked <b>Allow</b>. They can read your topics, reports,
            passages and ideas. Starting research and asking Tracer's AI are off unless the server turns them on, so a
            connected app does not spend your daily LLM budget. Names are chosen by the apps themselves.
          </p>
          {disconnect.error && <ErrorNotice error={disconnect.error} failed="Couldn't disconnect" />}
          {apps.isPending && <SkeletonRows rows={3} columns={4} />}
          {apps.error && <ErrorNotice error={apps.error} failed="Couldn't load your connected apps" />}
          {apps.data?.length === 0 && (
            <div className="empty">
              <strong>No apps connected</strong>
              Add Tracer as an MCP server (<code>…/mcp</code>) in Claude Code, claude.ai or ChatGPT: they open Tracer's
              login and ask you to allow them.
            </div>
          )}
          {!!apps.data?.length && (
            <table className="table table-soft">
              <thead>
                <tr><th>App</th><th className="hide-small">Connected</th><th>Last active</th><th /></tr>
              </thead>
              <tbody>
                {apps.data.map((app) => (
                  <tr key={app.client_id}>
                    <td>
                      <div className="name" title={`client id ${app.client_id}`}>
                        <Plug size={16} />
                        <span>{app.name ?? <span className="muted">An app with no name</span>}</span>
                      </div>
                    </td>
                    <td className="muted nowrap hide-small" title={date.format(new Date(app.connected_at))}>
                      {relativeDate(app.connected_at)}
                    </td>
                    <td className="muted nowrap" title={date.format(new Date(app.last_active_at))}>
                      {relativeDate(app.last_active_at)}
                    </td>
                    <td className="nowrap" style={{ textAlign: "right" }}>
                      <button type="button" className="btn-outline btn-danger" disabled={pending === app.client_id}
                              onClick={() => onDisconnect(app)}>
                        {pending === app.client_id ? "Disconnecting…" : "Disconnect"}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </>
  );
}
