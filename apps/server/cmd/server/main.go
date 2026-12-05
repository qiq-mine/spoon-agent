package main

import (
	"log"
	"net/http"
	"os"

	apphttp "github.com/qiq-mine/spoon-agent/internal/http"
)

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}

	addr := ":" + port
	log.Printf("spoon-agent server listening on %s", addr)
	if err := http.ListenAndServe(addr, apphttp.NewRouter()); err != nil {
		log.Fatal(err)
	}
}
