/* IndexedDB Offline Scorecard Cache (public match data only; never stores auth tokens or passwords) */
(function (global) {
  const DB_NAME = "krikbuzz-offline-v1";
  const DB_VERSION = 1;
  const STORE_NAME = "matches";

  function openDb() {
    return new Promise((resolve, reject) => {
      if (!("indexedDB" in global)) {
        reject(new Error("IndexedDB not supported"));
        return;
      }
      const req = global.indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          db.createObjectStore(STORE_NAME, { keyPath: "matchId" });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("IndexedDB open failed"));
    });
  }

  async function saveMatchSnapshot(matchId, snapshot) {
    try {
      const db = await openDb();
      return await new Promise((resolve) => {
        const tx = db.transaction(STORE_NAME, "readwrite");
        const store = tx.objectStore(STORE_NAME);
        store.put({
          matchId,
          match: snapshot.match || null,
          balls: Array.isArray(snapshot.balls) ? snapshot.balls : [],
          analytics: snapshot.analytics || null,
          lastSeq: Number(snapshot.lastSeq || 0),
          cachedAt: snapshot.cachedAt || new Date().toISOString(),
        });
        tx.oncomplete = () => {
          db.close();
          resolve(true);
        };
        tx.onerror = () => {
          db.close();
          resolve(false);
        };
      });
    } catch {
      return false;
    }
  }

  async function loadMatchSnapshot(matchId) {
    try {
      const db = await openDb();
      return await new Promise((resolve) => {
        const tx = db.transaction(STORE_NAME, "readonly");
        const store = tx.objectStore(STORE_NAME);
        const req = store.get(matchId);
        req.onsuccess = () => {
          db.close();
          resolve(req.result || null);
        };
        req.onerror = () => {
          db.close();
          resolve(null);
        };
      });
    } catch {
      return null;
    }
  }

  global.KrikbuzzOfflineDB = {
    saveMatchSnapshot,
    loadMatchSnapshot,
  };
})(window);
