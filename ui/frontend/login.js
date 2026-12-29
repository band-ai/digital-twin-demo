// Mock login. Whatever the user types (or doesn't), redirect to the chat.
// The real auth wiring belongs here in a production deployment.

document.getElementById('login-form').addEventListener('submit', (ev) => {
  ev.preventDefault();
  // Tiny delay so the click feels like it did something.
  setTimeout(() => { window.location.href = '/'; }, 150);
});
