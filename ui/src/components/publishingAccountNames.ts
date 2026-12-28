import type { PublishingAccount } from "../lib/schedule";

export function accountNames(accounts: PublishingAccount[]) {
  const names = new Map<string, string>();
  for (const account of accounts) {
    const name = (account.displayName ?? "").trim();
    names.set(account.id, name && name !== account.id ? `${name} (${account.id})` : account.id);
  }
  return names;
}
