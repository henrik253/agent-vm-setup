// mongosh --nodb --file restore.js: loads a folder that dump.js wrote (AGENT_DB_BACKUP_DIR/DATABASE) into the database at
// AGENT_DB_RESTORE_URI. Only into empty collections: it never overwrites or mixes. The entry that a VM writes into the
// worklog when it is enrolled on a new host does not count.
const fs = require('fs'), path = require('path');
const name = process.env.AGENT_DB_NAME || 'agents', folder = path.join(process.env.AGENT_DB_BACKUP_DIR || '', name);
if (!process.env.AGENT_DB_RESTORE_URI) throw new Error('AGENT_DB_RESTORE_URI is not set');
const about = JSON.parse(fs.readFileSync(path.join(folder, '_about.json'), 'utf8'));
const target = connect(process.env.AGENT_DB_RESTORE_URI).getSiblingDB(name);
const used = (collection) => target.getCollection(collection).findOne(collection === 'worklog' ? { agent: { $ne: 'setup' } } : {}) !== null;
const full = Object.keys(about.collections).filter(used);
if (full.length) throw new Error(`the database ${name} there is not empty (${full.join(', ')}): nothing was changed`);
let all = 0;
for (const [collection, { documents, indexes }] of Object.entries(about.collections)) {
  const one = path.join(folder, `${collection}.jsonl`), many = path.join(folder, collection);
  const files = fs.existsSync(one) ? [one] : fs.readdirSync(many).sort().map((file) => path.join(many, file));
  let loaded = 0;
  if (!target.getCollectionNames().includes(collection)) target.createCollection(collection);
  for (const file of files) {
    const lines = fs.readFileSync(file, 'utf8').split('\n').filter(Boolean);
    for (let i = 0; i < lines.length; i += 500) {
      const batch = lines.slice(i, i + 500).map((line) => EJSON.parse(line, { relaxed: false }));
      loaded += Object.keys(target.getCollection(collection).insertMany(batch, { ordered: true }).insertedIds).length;
    }
  }
  for (const { key, name: index, ...options } of indexes) target.getCollection(collection).createIndex(key, { name: index, ...options });
  if (loaded !== documents) throw new Error(`${collection}: ${loaded} documents loaded, but the backup says ${documents}`);
  all += loaded;
}
print(`${all} documents in ${Object.keys(about.collections).length} collections restored`);
