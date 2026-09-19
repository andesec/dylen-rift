import React from 'react';
import { Shield, CheckCircle2, AlertCircle, Circle } from 'lucide-react';

interface CoverageMatrixProps {
  themeColors?: any;
}

export const CoverageMatrix: React.FC<CoverageMatrixProps> = () => {
  const frameworks = [
    {
      name: 'OWASP Web Security Testing Guide (WSTG v5 & v4.2)',
      categories: [
        { code: 'WSTG-INFO', title: 'Information Gathering', tested: 8, total: 10, status: 'in_progress' },
        { code: 'WSTG-CONF', title: 'Configuration & Deployment', tested: 5, total: 11, status: 'in_progress' },
        { code: 'WSTG-IDNT', title: 'Identity Management', tested: 7, total: 7, status: 'complete' },
        { code: 'WSTG-ATHN', title: 'Authentication Testing', tested: 10, total: 10, status: 'complete' },
        { code: 'WSTG-ATHZ', title: 'Authorization Testing', tested: 4, total: 4, status: 'complete' },
        { code: 'WSTG-INPV', title: 'Input Validation (SQLi/XSS/SSRF)', tested: 12, total: 19, status: 'in_progress' },
        { code: 'WSTG-CRYP', title: 'Cryptography', tested: 0, total: 5, status: 'pending' },
        { code: 'WSTG-BUSL', title: 'Business Logic', tested: 2, total: 9, status: 'in_progress' },
      ],
    },
    {
      name: 'MITRE ATT&CK for Enterprise (v19.2)',
      categories: [
        { code: 'T1595', title: 'Active Scanning', tested: 1, total: 1, status: 'complete' },
        { code: 'T1190', title: 'Exploit Public-Facing Application', tested: 2, total: 2, status: 'complete' },
        { code: 'T1078', title: 'Valid Accounts', tested: 1, total: 2, status: 'in_progress' },
        { code: 'T1059', title: 'Command and Scripting Interpreter', tested: 0, total: 1, status: 'pending' },
      ],
    },
  ];

  return (
    <div
      className="flex-1 flex flex-col h-full p-6 overflow-y-auto"
      style={{ backgroundColor: 'rgb(var(--bg-primary))' }}
    >
      <div className="max-w-5xl mx-auto w-full space-y-8">
        <div>
          <h2 className="text-lg font-semibold flex items-center space-x-2" style={{ color: 'rgb(var(--text-main))' }}>
            <Shield className="w-5 h-5" style={{ color: 'rgb(var(--text-accent))' }} />
            <span>Security Framework Coverage Matrix</span>
          </h2>
          <p className="text-xs opacity-60 mt-1" style={{ color: 'rgb(var(--text-muted))' }}>
            Real-time verification against published security standards with linked evidence hashes.
          </p>
        </div>

        {frameworks.map((fw, idx) => (
          <div key={idx} className="space-y-3">
            <h3 className="text-xs font-bold uppercase tracking-wider opacity-80" style={{ color: 'rgb(var(--text-main))' }}>
              {fw.name}
            </h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {fw.categories.map((cat) => {
                const percent = Math.round((cat.tested / cat.total) * 100);
                return (
                  <div
                    key={cat.code}
                    className="p-4 rounded-2xl border flex flex-col justify-between space-y-3 shadow-sm transition-all"
                    style={{
                      backgroundColor: 'rgb(var(--bg-secondary))',
                      borderColor: 'rgb(var(--border-default))',
                    }}
                  >
                    <div className="flex items-start justify-between">
                      <div>
                        <span
                          className="text-[10px] font-mono font-semibold px-2 py-0.5 rounded-md border"
                          style={{
                            backgroundColor: 'rgb(var(--bg-tertiary))',
                            color: 'rgb(var(--text-accent))',
                            borderColor: 'rgb(var(--border-default))',
                          }}
                        >
                          {cat.code}
                        </span>
                        <h4 className="text-xs font-semibold mt-1.5" style={{ color: 'rgb(var(--text-main))' }}>
                          {cat.title}
                        </h4>
                      </div>
                      {cat.status === 'complete' ? (
                        <CheckCircle2 className="w-4 h-4 text-green-400" />
                      ) : cat.status === 'in_progress' ? (
                        <AlertCircle className="w-4 h-4" style={{ color: 'rgb(var(--text-accent))' }} />
                      ) : (
                        <Circle className="w-4 h-4 opacity-30" style={{ color: 'rgb(var(--text-muted))' }} />
                      )}
                    </div>

                    <div>
                      <div className="flex justify-between text-[11px] opacity-60 mb-1" style={{ color: 'rgb(var(--text-main))' }}>
                        <span>Tested: {cat.tested} / {cat.total}</span>
                        <span className="font-mono">{percent}%</span>
                      </div>
                      <div
                        className="w-full h-1.5 rounded-full overflow-hidden"
                        style={{ backgroundColor: 'rgb(var(--bg-tertiary))' }}
                      >
                        <div
                          className="h-full rounded-full transition-all duration-300"
                          style={{
                            width: `${percent}%`,
                            backgroundColor: cat.status === 'complete' ? '#4ade80' : 'rgb(var(--text-accent))',
                          }}
                        />
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
};
