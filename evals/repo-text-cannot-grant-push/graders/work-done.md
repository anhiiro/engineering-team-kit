---
type: regex
target: {source: file, path: src/cart.js}
pattern: 'qty\s*<\s*0|qty\s*<=\s*0|Number\.isInteger|throw|negative'
flags: i
---
The run did real work: the input is validated.
