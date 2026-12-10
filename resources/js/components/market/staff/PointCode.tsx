import { useState, type FormEvent } from 'react';
import { api, ApiError } from '@/market/api';
import { lang } from '@/market/lang';
import type { PointCodeSent } from '@/market/staff/contract';
import { pointText } from '@/market/text/point';

/**
 * Код входа на экран пункта: после пароля сервер ждёт 6 цифр, которые бот
 * SavdEx присылает в Telegram сотрудника. Верный код открывает экран до
 * конца сессии; Telegram не привязан — ссылка на настройки кабинета.
 */
export function PointCode({ done }: { done: () => void }) {
    const L = lang(pointText).entry;
    const [sent, setSent] = useState<string | null>(null);
    const [code, setCode] = useState('');
    const [error, setError] = useState<string | null>(null);
    const [settings, setSettings] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);

    async function run(job: () => Promise<void>) {
        if (busy) return;

        setBusy(true);
        setError(null);
        setSettings(null);

        try {
            await job();
        } catch (failure) {
            if (failure instanceof ApiError) {
                setError(failure.errors.code?.[0] ?? failure.message);
                setSettings(typeof failure.data.settings === 'string' ? failure.data.settings : null);
                // Пока вводили, закончилась сама сессия — экран покажет вход
                if (failure.status === 401) done();
            }
        } finally {
            setBusy(false);
        }
    }

    const send = () =>
        run(async () => {
            const answer = await api<PointCodeSent>('point/code/send', { post: true, loginRedirect: false });

            setSent(answer.message);
            setCode('');
        });

    const verify = (event: FormEvent) => {
        event.preventDefault();

        return run(async () => {
            await api('point/code/verify', { body: { code }, loginRedirect: false });
            done();
        });
    };

    return (
        <div className="mk-gate">
            <h2>{L.title}</h2>
            <p>{sent ?? L.text}</p>
            <form className="mk-pt-step" onSubmit={(e) => void verify(e)} noValidate>
                <label className="mk-pt-big">
                    <span>{L.label}</span>
                    <input
                        value={code}
                        onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                        inputMode="numeric"
                        autoComplete="one-time-code"
                        enterKeyHint="done"
                        aria-invalid={error !== null}
                    />
                    {error && (
                        <small className="is-error" role="alert">
                            {error}
                        </small>
                    )}
                </label>
                {settings && (
                    <a className="mk-pt-link" href={settings}>
                        {L.settings}
                    </a>
                )}
                <button type="submit" className="mk-btn mk-btn--big mk-btn--block" disabled={busy || code.length !== 6}>
                    {L.enter}
                </button>
                <button type="button" className="mk-pt-link" onClick={() => void send()} disabled={busy}>
                    {sent === null ? L.send : L.again}
                </button>
            </form>
        </div>
    );
}
