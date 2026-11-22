export function shouldProcessMessageUpsert({
  type,
  message,
  isConnectedAccount,
  bridgeStartedAt,
}) {
  if (type === 'notify') return true;
  if (type !== 'append' || message.key?.fromMe !== true || !isConnectedAccount) {
    return false;
  }

  const timestamp = Number(message.messageTimestamp);
  return Number.isFinite(timestamp) && timestamp >= bridgeStartedAt - 120;
}
