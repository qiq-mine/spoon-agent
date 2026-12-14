package apphttp

import (
	"net/http"

	"github.com/go-chi/chi/v5"
)

const healthBody = `{"status":"ok"}`

func Health(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write([]byte(healthBody))
}

func NewRouter() http.Handler {
	r := chi.NewRouter()
	r.Get("/healthz", Health)
	return r
}
