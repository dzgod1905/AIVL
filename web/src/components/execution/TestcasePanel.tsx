export default function TestcasePanel() {
  return (
    <div className="flex flex-col h-full bg-white rounded shadow">
      <div className="border-b p-3">
        <button className="bg-cyan-300 px-4 py-2 rounded">
          Status Filter
        </button>
      </div>

      <div className="flex-1 flex items-center justify-center text-3xl font-bold">
        Table Testcase
      </div>

      <div className="border-t flex justify-end p-3">
        <button className="bg-cyan-300 px-6 py-2 rounded">
          Next
        </button>
      </div>
    </div>
  );
}