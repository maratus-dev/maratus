# Design: several entities of a model

The rule is in SEMANTICS.md, section 2; the keys in docs/reference.md (`entities` of the model and of a fact, `entity` of a request).
It answers one question of the software-as-a-service field: "of the users and of the organisations that joined in a month, how many are active one,
two and three months later?" With one entity the users' cohorts were dimensions written by hand, without life windows, steps of life or trims.

## How others do it

- Amplitude (accounts) and Mixpanel (group analytics) are the only ones with a life: a report's counting unit is switched from users to a group type, for
  the whole report; events without the group's key are left out of it.
- MetricFlow declares many entities in a semantic model, as join keys; a conversion metric names the one it is counted by. No entity has an age.
- Cube, LookML, Malloy: joined cubes or views; DAX: a table per entity, the count written over the one meant.

## Decisions

1. One entity per request, as one anchor per request (Amplitude, Mixpanel). The users' curve and the organisations' are two requests: their rows are
   cohorts of different things, and a row that holds both invites a division of one by the other (active users of an organisations' cohort over
   new users of the month: 171 %).
2. A fact names a column for each entity. It is not derived through a join: the organisation of an event is the one written on it, which a user who
   moved to another would change for the past.
3. The picked entity takes the place of `entity`: every rule reads it, as a request's `anchor` takes the place of the entity's anchor, so there is no second
   set of rules. The model is built once more per entity when it is loaded (`model/choices.py`), with all of its checks; a request is compiled against the
   one it picks (`request_model.with_entity`), and the modules that read `Model.entity` know nothing of the others.
4. A name whose value is one per entity (a trim by revenue, a median per entity, a band of a measure) follows the picked entity, as it follows
   a picked anchor. The other choice, a second name for each, doubles a model; a note names them instead, because the same name has two numbers.
5. What cannot be loaded for an entity is refused in a request with the reason of the check, not an error of the model: revenue per organisation is a
   sound measure of a model whose users pay nothing.
6. Not built: experiments, rollups and stored samples of another entity than the model's own; a measure that pins its entity (`@entity(users)`, to divide a
   users' number by an organisations' one in a formula); two entities on one table.
7. Everything the model writes loads for its `entity`: a dimension or a trim that only another entity can have (the state of a fact that names users alone) is an
   error of the model, not left out as in the other direction. Choose as `entity` the one the model says most of; a mistyped name must not pass as "of another entity".
