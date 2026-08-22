export async function gracefulShutdown({ server, supervisor }) {
  const closed = new Promise((resolve, reject) => {
    server.close((error) => {
      if (error) reject(error);
      else resolve();
    });
  });

  let workerError;
  try {
    await supervisor.stopAll();
  } catch (error) {
    workerError = error;
  } finally {
    server.closeAllConnections?.();
  }

  await closed;
  if (workerError) throw workerError;
}
