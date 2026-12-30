// mongosh --file dump.js: writes the database it is signed in to into the folder AGENT_DB_BACKUP_DIR, one document per
// line (canonical extended JSON, so every type survives), all collections as they were at one moment.
//
//   agents/worklog.jsonl        a collection, sorted by _id: git then stores only the lines that changed
//   agents/jobs/0.jsonl … f     a large one, split by a hash of _id: GitHub takes no file over 100 MB
//   agents/_about.json          when, how many documents, and the indexes
const fs = require('fs'), path = require('path'), crypto = require('crypto');
const LARGE = 5 * 1024 * 1024;
const root = process.env.AGENT_DB_BACKUP_DIR;
if (!root) throw new Error('AGENT_DB_BACKUP_DIR is not set');
const name = db.getName(), folder = path.join(root, name);
const at = db.getMongo().startSession({ snapshot: true }).getDatabase(name);
const known = new Set(fs.existsSync(folder) ? fs.readdirSync(folder) : []);
fs.mkdirSync(folder, { recursive: true });
const about = { database: name, collections: {} }, written = new Set(['_about.json']);
const byName = (a, b) => (a.name < b.name ? -1 : 1);     // the server gives them in any order, and an unchanged database makes no commit
for (const { name: collection } of db.getCollectionInfos({ type: 'collection' }, { nameOnly: true }).sort(byName)) {
  if (collection.startsWith('system.')) continue;
  if (!/^[A-Za-z0-9_-]+$/.test(collection)) throw new Error(`unexpected collection name ${JSON.stringify(collection)}`);
  // Once split, a collection stays split: otherwise it would be written anew whenever its size crosses the line.
  const split = known.has(collection) || db.getCollection(collection).stats().size > LARGE;
  const files = {};
  const open = (part) => {
    const file = split ? path.join(folder, collection, `${part}.jsonl`) : path.join(folder, `${collection}.jsonl`);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    return { fd: fs.openSync(`${file}.new`, 'w', 0o600), file, lines: [] };
  };
  const flush = (f) => { if (f.lines.length) fs.writeSync(f.fd, f.lines.join('')); f.lines = []; };
  if (split) for (const part of '0123456789abcdef') files[part] = open(part); else files.all = open();
  let documents = 0;
  at.getCollection(collection).find({}, {}, { promoteValues: false }).sort({ _id: 1 }).forEach((doc) => {
    const part = split ? crypto.createHash('sha1').update(EJSON.stringify({ _id: doc._id }, { relaxed: false })).digest('hex')[0] : 'all';
    files[part].lines.push(`${EJSON.stringify(doc, { relaxed: false })}\n`);
    if (files[part].lines.length > 200) flush(files[part]);
    documents += 1;
  });
  for (const f of Object.values(files)) { flush(f); fs.closeSync(f.fd); fs.renameSync(`${f.file}.new`, f.file); }
  written.add(split ? collection : `${collection}.jsonl`);
  const indexes = db.getCollection(collection).getIndexes().filter((index) => index.name !== '_id_').map(({ v, ns, ...index }) => index).sort(byName);
  about.collections[collection] = { documents, indexes };
}
// A collection that was dropped goes out of the folder too; git keeps what it was.
for (const old of known) if (!written.has(old)) fs.rmSync(path.join(folder, old), { recursive: true });
fs.writeFileSync(path.join(folder, '_about.json'), `${JSON.stringify(about, null, 1)}\n`, { mode: 0o600 });
print(`${Object.values(about.collections).reduce((sum, c) => sum + c.documents, 0)} documents in ${Object.keys(about.collections).length} collections`);
