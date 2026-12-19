import type { PublishingAccount, ScheduleCapabilities } from "../lib/schedule";

import { accountNames } from "./publishingAccountNames";

interface Props {
  capabilities: ScheduleCapabilities;
  selected: string[];
  clipCount: number;
  disabled: boolean;
  onChange: (ids: string[]) => void;
}

export default function PublishingAccounts({
  capabilities,
  selected,
  clipCount,
  disabled,
  onChange,
}: Props) {
  const { accounts, platforms } = capabilities;
  const names = accountNames(accounts);
  const groups = new Map<string, PublishingAccount[]>();
  for (const account of accounts) {
    const group = groups.get(account.platform);
    if (group) group.push(account);
    else groups.set(account.platform, [account]);
  }
  const deliveries = clipCount * selected.length;
  return (
    <fieldset className="stack tight min-w-0" disabled={disabled}>
      <legend className="small font-medium">
        Publishing accounts &middot; {selected.length} selected
      </legend>
      <p className="small muted" aria-live="polite">
        {clipCount} {clipCount === 1 ? "clip" : "clips"} &times;{" "}
        {selected.length} {selected.length === 1 ? "account" : "accounts"} ={" "}
        {deliveries} {deliveries === 1 ? "delivery" : "deliveries"}
      </p>
      {Array.from(groups, ([platform, group]) => {
        const label =
          platforms.find((item) => item.id === platform)?.label || platform;
        const count = group.filter(({ id }) => selected.includes(id)).length;
        return (
          <fieldset
            key={platform}
            className="min-w-0 border-t border-line-soft"
          >
            <legend className="small font-medium pr-2">
              {label} &middot; {count} selected
            </legend>
            {group.map((account) => (
              <label key={account.id} className="row gap-2 py-1">
                <input
                  type="checkbox"
                  aria-label={`${label} ${names.get(account.id)}${!account.publishingAvailable && account.reason ? `, ${account.reason}` : ""}`}
                  checked={selected.includes(account.id)}
                  disabled={!account.publishingAvailable}
                  onChange={(event) =>
                    onChange(
                      event.target.checked
                        ? [...selected, account.id]
                        : selected.filter((id) => id !== account.id),
                    )
                  }
                />
                <span className="min-w-0 wrap-break-word">
                  {names.get(account.id)}
                  {!account.publishingAvailable && (
                    <span className="block small muted">
                      {account.reason || "Unavailable"}
                    </span>
                  )}
                </span>
              </label>
            ))}
          </fieldset>
        );
      })}
      {!accounts.length ? (
        <p className="small muted">
          Connect a publishing account in Settings first.
        </p>
      ) : (
        !accounts.some((account) => account.publishingAvailable) && (
          <p className="small text-danger">
            No connected accounts are ready to publish.
          </p>
        )
      )}
    </fieldset>
  );
}
