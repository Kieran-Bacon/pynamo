# Streams

`pynamo.streams` runs your code after items change. DynamoDB publishes every change to an item, whether it's an insert, a modification or a removal, to a Kinesis data stream. Lambda reads that stream in batches, and `DynamoStreamHandler` validates the item before and after each change as one of your pydantic models and calls the function registered for it.

This is the event-driven half of a pynamo application. A [resolver](api.md) or any other writer only has to [store a model](models.md); the follow-on work, such as sending notifications, keeping counts, copying data to a search index or auditing changes, happens here. The follow-on work runs after the write has succeeded, and no writer needs to know about it.

## Setting up the stream

`DynamoStreamHandler` reads DynamoDB changes delivered through Kinesis Data Streams. It needs:

1. **A Kinesis streaming destination on the table.** This publishes each item change to a Kinesis data stream, including the item before (`OldImage`) and after (`NewImage`) the change. Only Kinesis delivery is supported: Lambda events from DynamoDB Streams have a different shape. A change without its item images raises `HandlerNotFoundError`.
2. **A Lambda function with an event source mapping on that Kinesis stream.** Turn on `ReportBatchItemFailures` in the mapping's function response types, so Lambda retries from the record the handler reports rather than repeating the whole batch.

## Registering handlers

Create a `DynamoStreamHandler` and decorate functions with `handle`, naming the model whose changes they handle:

```python
from pynamo.streams import DynamoStreamHandler

stream = DynamoStreamHandler()


@stream.handle(Order, events=["INSERT"])
def on_order_placed(old: Order | None, new: Order | None) -> None:
    """Email the customer a confirmation of their new order."""
    ...


@stream.handle(Order, events=["MODIFY"])
def on_order_updated(old: Order | None, new: Order | None) -> None:
    """Tell the customer when their order ships."""
    if old.status != "shipped" and new.status == "shipped":
        ...
```

Every handler is called with the item's old and new images, validated as the model:

| Event | `old` | `new` |
| --- | --- | --- |
| `INSERT`: the item was created | `None` | the item |
| `MODIFY`: the item was changed | the item before | the item after |
| `REMOVE`: the item was deleted | the item | `None` |

`events` defaults to all three, so a handler can check which images are present to tell the changes apart. `handle` returns the function unchanged, so it can still be called directly in tests.

The model can be any pydantic model. A `DynamoModel` is the natural choice, since the images are the stored items. The images also hold the generated key attributes, such as `PK` and `SK`, and pydantic ignores those because the model doesn't declare them.

The images are validated with `model_validate`, so they aren't attached to a table or checkpointed like models read with `get`. Calling `put` on one writes the whole item to the default table; to change the item, `update` it, or `get` it and then `put` it.

Handlers are plain functions, called one record at a time in batch order. `async def` handlers aren't awaited, and return values are discarded.

## How a change finds its handler

A single table holds many item types, so each change has to be matched to a model. For each record, the handler:

1. Validates the old image, or the new image for an `INSERT`, against each model registered for the event, in registration order. The first model that validates is chosen.
2. Validates the other image as the same model, and calls the function registered for that model and event.

Models are matched by validation, not by key, so a model can accept another item type's changes when its fields are a subset of the other's, or when lax conversions let the other's values through. Register the more specific model first, and give item types a required field the others lack. Generated key attributes such as `PK` and `SK` can't tell models apart, because pydantic ignores attributes a model doesn't declare.

## Running in Lambda

Use the handler's `lambda_handler` as the function's entry point:

```python
def lambda_handler(event, context):
    return stream.lambda_handler(event, context)
```

It processes the batch's records in order and returns a partial batch response for Lambda.

## Combining handlers

Handlers can be split across modules, one per area of the application, and merged with `add`:

```python
stream = DynamoStreamHandler()
stream.add(orders.stream)
stream.add(users.stream)
```

A registration from the added handler replaces any existing one for the same model and event.

## Failures and retries

| What happens | Result |
| --- | --- |
| A handler raises | The exception is logged with the item's primary key, and processing moves on to the next record. The failed change isn't retried. |
| A handler raises, with `raise_on_error=True` | `UnhandledUserCodeException` is raised from the handler's exception. The invocation fails, and Lambda retries the whole batch. |
| No registered model accepts a change, or the chosen model rejects its second image | `HandlerNotFoundError` is raised. The invocation fails, and Lambda retries the whole batch. |
| The invocation is about to time out | One second before the deadline, processing stops. The unfinished record is reported as a batch item failure, so Lambda retries from it. |

Pass `raise_on_error` to `lambda_handler` to stop on the first failing handler:

```python
def lambda_handler(event, context):
    return stream.lambda_handler(event, context, raise_on_error=True)
```

A failed invocation is retried from the start of the batch, and a timeout from the unfinished record, so handlers that already ran for earlier records run again. AWS also documents that Kinesis Data Streams for DynamoDB can deliver a change more than once, and out of order. Handlers should be idempotent, and can compare `ApproximateCreationDateTime` or the item's own version if order matters.

An unmatched change fails the whole invocation, and Lambda retries the batch until the record succeeds or expires from the stream, so records behind it on the same shard wait until then. Register a handler for every item type and event the table produces, or limit retries on the event source mapping with `MaximumRetryAttempts` and `BisectBatchOnFunctionError`.

The timeout is raised as `LambdaTimeoutException` inside whatever handler is running, so a handler that catches every `Exception` must re-raise it; one that swallows it lets processing carry on until Lambda kills the invocation, and the whole batch is retried. The timeout is scheduled with `signal.alarm`, which replaces any other `SIGALRM` handler while the batch runs. Where `SIGALRM` doesn't exist, such as on Windows, there's no timeout handling; Lambda runs on Linux, so this only affects local runs.

## Errors

- `HandlerNotFoundError`: a change has no handler for its event, no registered model accepts it, the model chosen by its old image rejects the new one, or it carries no item images. It names the item by its primary key.
- `UnhandledUserCodeException`: a handler raised while `raise_on_error` was set. The handler's exception is its `__cause__`.
- `LambdaTimeoutException`: raised in the running handler one second before the invocation times out. `lambda_handler` catches it and reports the unfinished record for retry, so it only reaches your code inside a handler.

## What's logged

A change is named in logs and errors by its event, model and the item's primary key, never by the values in its images. At `DEBUG`, each model that rejects a change is logged with the field and type of each validation failure. To see the values, look the item up by its key, or log what you need from inside the handler.

Two things can still carry personal data:

- **Primary keys.** Build key templates from opaque identifiers, such as a user ID, rather than an email address or a name.
- **Your handlers' exceptions.** They're logged with their traceback, message included. Avoid putting item values in your own messages; pydantic quotes the failing value in its errors unless the model sets `hide_input_in_errors=True` in its `model_config`.
