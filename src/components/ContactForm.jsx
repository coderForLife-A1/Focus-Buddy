export default function ContactForm({ className = "" }) {
    return (
        <section
            role="status"
            className={`w-full rounded-2xl border border-zinc-800 bg-zinc-900/80 p-6 shadow-lg shadow-black/20 ${className}`.trim()}
        >
            <h2 className="text-lg font-semibold text-gray-100">Contact submissions are unavailable</h2>
            <p className="mt-2 text-sm leading-6 text-zinc-400">
                This app does not currently have a configured contact service, so messages cannot be sent.
            </p>
        </section>
    );
}