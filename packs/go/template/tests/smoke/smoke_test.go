package smoke

import (
	"testing"

	"ark-project/src/app"
)

func TestSmoke_hello(t *testing.T) {
	if app.Hello() != "ok" {
		t.Fatal("Hello() is not ok")
	}
}
