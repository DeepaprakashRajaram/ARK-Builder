run "smoke_hello" {
  module {
    source = "./src/app"
  }

  variables {
    name = "ark"
  }

  assert {
    condition     = output.greeting == "hello, ark"
    error_message = "the greeting is wrong"
  }
}
