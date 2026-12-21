## Code styling
- Every new or modified function, class, and module must include concise, and informative documentation.
- There should be inline comments that explains blocks of code logic.
- Inline comments should aim to be a single line long.

## Design principles
- A module should always be able to be read top to bottom with all references already explained before their use. E.g. Whenever possible, place a function definition before the function is called in code.
- Inside a class, private methods should appear before public methods.
- Prefer simple, explicit constraints over complex features. If a feature provides minimal value at the cost of great complexity, discuss alternatives or whether it is valid first and explain the trade-off before implementing full support.
- One line methods on classes are generally acceptable, such as a method delegating to another object or a property naming a value. One line module-level functions are to be heavily scrutinised: inline them unless they name a non-obvious idea or remove real repetition. Bring up for discussion before adding.