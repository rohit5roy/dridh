// One reader of `dridh ui state` per workspace folder, shared by every panel in the window: the same rules as src/state-reader.ts
// (the stamp is read as a file, not by starting a process; one read at a time; a changed stamp, an action or 30 s starts a read;
// failures back off). The host calls `tick()` every 1.5 s while a panel is on screen; nothing here sleeps or starts a timer.
"use strict";

function createReader(options) {
    const fallbackMs = options.fallbackMs || 30000;
    const maxBackoff = options.maxBackoffMs || 60000;
    const now = options.now || (() => Date.now());
    let snapshot = { state: undefined, error: undefined, at: undefined };
    let inFlight;
    let lastStamp;
    let lastRead = 0;
    let failures = 0;
    let retryAt = 0;
    const stats = { stateReads: 0, stampReads: 0, failures: 0 };

    function read() {
        if (inFlight) return inFlight;
        stats.stateReads++;
        inFlight = Promise.resolve().then(() => options.readState()).then(
            (state) => { failures = 0; retryAt = 0; snapshot = { state, error: undefined, at: now() }; },
            (error) => { stats.failures++; failures++; retryAt = now() + Math.min(maxBackoff, 1000 * 2 ** failures); snapshot = { state: snapshot.state, error, at: now() }; },
        ).then(() => { inFlight = undefined; lastRead = now(); if (options.changed) options.changed(snapshot); return snapshot; });
        return inFlight;
    }

    async function tick() {
        stats.stampReads++;
        let stamp;
        try { stamp = await options.readStamp(); } catch (_e) { stamp = undefined; }
        if (now() < retryAt) return snapshot;
        const changed = stamp !== undefined && stamp !== lastStamp;
        const stale = now() - lastRead >= fallbackMs;
        if (stamp !== undefined) lastStamp = stamp;
        if (changed || stale) await read();
        return snapshot;
    }

    return { tick, refresh() { retryAt = 0; return read(); }, snapshot: () => snapshot, stats };
}

module.exports = { createReader };
